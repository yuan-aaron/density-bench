"""Run one calibrated trace serially on a prepared Linux host, using the shared workload configuration."""
import argparse,base64,secrets,csv,fcntl,hashlib,importlib.metadata,io,json,os,re,select,shutil
import subprocess,sys,tarfile,threading,time,urllib.request
from pathlib import Path
import experiment,selection
from payload import prepare
from experiment import ROOT, check_replay

HERE=Path(__file__).resolve().parent
BASE=ROOT/"runners/density-native"
SNAPSHOT=ROOT/"experiment-checks/env_snapshot.py"


cases=selection.CATALOG
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument("mode",choices=("check","calibrate","trial","measure"))
parser.add_argument("case",choices=cases)
parser.add_argument("experiment",help="local experiment name under perf-results/")
parser.add_argument("--qemu",nargs=2,type=int,metavar=("PID","START_TICKS"),help="monitor the identified background VM")
args=parser.parse_args()
try:
    WORK=experiment.directory(ROOT,args.experiment)
except ValueError as error:
    parser.error(str(error))
RAW=WORK/"raw"
OUT=RAW/f"{args.mode}-{args.case}"
os.chdir(HERE)
arch=os.uname().machine
if arch not in ("x86_64","aarch64"):parser.error("unsupported topology")
from cubesandbox import Sandbox,Config
import observer,localbox
POLICY="quota"
MEMS=observer.MEMS
ARMS=experiment.ENVIRONMENTS
case=cases[args.case]
KEY,ALIAS,PROJECT=case["instance_id"],case["image_case"],case["workdir"]
STEPS,JARS,TRACE_SHA=case["steps"],case["artifacts"].get("input_jars"),case["trace_sha256"]
LANGUAGE=case.get("language","java")
JAVA=LANGUAGE=="java"
CRITICAL=sorted(check_replay.LIMITS[KEY])
MAVEN=case["groups"].get("maven",[])
JDBC=(args.case=="jdbc")
INPUTS=Path(os.environ["SINGLE_INPUTS"]).resolve(strict=True)
manifest=selection.load(WORK)
selection.require_same(manifest,selection.load(INPUTS))
selection.require_same(manifest,selection.load(BASE/"prep"))
options=manifest[args.case]
SOURCE=BASE/"suite/traces"/(KEY+".json")
INFO=BASE/"prep/configured"/(KEY+".json")
REF=(BASE/"x86-b/reference"/(KEY+".json") if arch=="x86_64" else
     ROOT/"datasets/arm-a-java-quota-20261225/raw/quota"/args.case/"reference.json")
if not JAVA:
    REF=(BASE/"prep/reference"/arch/(KEY+".json") if case["reference_sha256"][arch] else
         check_replay.ROOT/"kp/reference"/(KEY+".json"))
CPUS="0-383"
UID=53049
freq=sorted(Path("/sys/devices/system/cpu/cpufreq").glob("policy[0-9]*"))
if not freq:raise RuntimeError("missing CPU frequency policies")

API="http://localhost:3000"

os.environ['NO_PROXY']=os.environ['no_proxy']='*'
timer=time.perf_counter
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def save(p,obj):p.write_text(json.dumps(obj,indent=2,ensure_ascii=False)+"\n")
def check(ok,why):
    if not ok:raise RuntimeError(why)
def get(url):
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url,timeout=5) as f:
        return json.load(f)
def live():return {r['sandboxID'] for r in get(API+'/sandboxes')} | localbox.active_ids()

def snapshot(path,against=None,pid=None):
    expected=json.loads((WORK/"preflight.json").read_text())
    cmd=[sys.executable,"-IB",str(SNAPSHOT),"--out",str(path),
         "--machine-id-sha256",expected["machine_id_sha256"]]
    if expected.get("manual",{}).get("prefetch"):cmd.extend(["--manual","prefetch="+expected["manual"]["prefetch"]])
    if against:cmd.extend(["--against",str(against)])
    if pid:cmd.extend(["--pid",str(pid)])
    subprocess.run(cmd,check=True)
    experiment.verify_snapshot(path,expected)

def monitor_vm(stop):
    if not args.qemu:return
    proc=Path("/proc")/str(args.qemu[0])
    high=0
    try:
        with (RAW/(OUT.name+"-qemu.csv")).open("x",buffering=1) as log:
            print("epoch,cpu,rss_kib,hugetlb_kib",file=log)
            last=None
            while True:
                stat=(proc/"stat").read_text().split()
                check(stat[1]=="(qemu-kvm)" and int(stat[21])==args.qemu[1],"QEMU identity changed")
                now=timer()
                ticks=int(stat[13])+int(stat[14])
                status=dict(line.split(":",1) for line in (proc/"status").read_text().splitlines())
                if last:
                    cpu=(ticks-last[1])/os.sysconf("SC_CLK_TCK")/(now-last[0])
                    print(time.time(),cpu,status["VmRSS"].split()[0],status["HugetlbPages"].split()[0],sep=",",file=log)
                    high=high+1 if cpu>1 else 0
                    check(high<3,"QEMU sustained over one CPU")
                last=now,ticks
                if stop.wait(1):return
    except Exception as e:
        (WORK/"STOP").write_text(str(e))
        print("QEMU monitor stopped:",e,flush=True)
def node():
    n,=get('http://localhost:3010/internal/v1/nodes')
    check(n["Healthy"] and not n['SchedulingDisabled'],"node not healthy")
    return n
def guards():
    check(not live(),"other sandbox present")
    check(not (BASE/"STOP").exists() and not (WORK/"STOP").exists(),"STOP")
    check(shutil.disk_usage('/').free>6*2**30 and shutil.disk_usage(WORK).free>22*2**30,"insufficient disk space")
    check(int(Path("/proc/meminfo").read_text().split("MemAvailable:")[1].split()[0])>80*1024**2,"memory pressure")
    check(os.getloadavg()[0]<25,"host load changed")
    for p in Path("/proc").glob("[0-9]*"):
        try:check(p.stat().st_uid!=UID,"UID occupied")
        except FileNotFoundError:pass
    node()
    masks=observer._status(Path("/proc/self"))
    check(masks["Cpus_allowed_list"]==CPUS and masks["Mems_allowed_list"]==MEMS,"host scheduling range changed")
    check(shutil.disk_usage("/dev/shm").free>0,"shared memory full")
def sample():
    v=list(map(int,Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    vm={row.split()[0]:int(row.split()[1]) for row in Path("/proc/vmstat").read_text().splitlines()
        if row.startswith(("pswpin ","pswpout "))}
    return dict(epoch=time.time(),load1=os.getloadavg()[0],cpu_total=sum(v),cpu_idle=sum(v[3:5]),
        mem_kib=int(Path("/proc/meminfo").read_text().split("MemAvailable:")[1].split()[0]),**vm)
def frequencies():
    gov=sorted(set((p/"scaling_governor").read_text().strip() for p in freq))
    khz=[int((p/"scaling_cur_freq").read_text()) for p in freq]
    check(gov==["performance"],"governor changed")
    return dict(governors=gov,policies=len(freq),min_khz=min(khz),max_khz=max(khz))
def busy(a,b,c="cpu"):
    return 100*(1-(b[c+"_idle"]-a[c+"_idle"])/max(1,b[c+"_total"]-a[c+"_total"]))
def check_quiet():
    guards()
    a=sample();time.sleep(2);b=sample()
    check(busy(a,b)<6,"CPU occupied at entry")
    return [a,b]

spec=json.loads(INFO.read_text())
trace=json.loads(SOURCE.read_text())
reference_lock=case["reference_sha256"][arch] or check_replay.LOCK[KEY]
check(sha(REF)==reference_lock,"unreviewed reference")
ref=json.loads(REF.read_text())
image=next(r for r in csv.DictReader((INPUTS/"images.csv").open()) if r["case"]==ALIAS)
template=image['template_id']
check(template==options["template"],"template mismatch")
check(spec["image"]==(case["images"][arch] or options["image"]),"manifest image mismatch")
if JAVA:
    check(spec["digest"]==ref["image"]==image["image"]==case["images"][arch].split("@")[1],"image mismatch")
else:
    check(spec["arch"]=={"aarch64":"arm64","x86_64":"amd64"}[arch] and
          spec["instance_id"]==KEY and spec["language"]==LANGUAGE and
          spec["head"].startswith(case["source_commit"]),"wrong platform or source")
    check(re.fullmatch(r"sha256:[0-9a-f]{64}",image["image"]) and
          spec["digest"]==image["image"] and spec["image"].endswith("@"+spec["digest"]),"image mismatch")
    if case["reference_sha256"][arch]:check(ref["image"]==spec["digest"],"published image mismatch")
    ref=dict(ref,image=spec["digest"])
check(spec["workdir"]==trace["workdir"]==PROJECT and len(trace["steps"])==ref["steps"]==STEPS,"trace mismatch")
check(sha(SOURCE)==TRACE_SHA,"changed input")
check(trace['source_sha256']==ref['source_sha256']==sha(INPUTS/(KEY+".replay.json")),"changed original trace")
check([s["action"] for s in trace['steps']]==[s['action'] for s in json.loads((INPUTS/(KEY+".replay.json")).read_text())["trajectory"][:-1]],"action mismatch")
check(not ref["errors"] and all(ref["pipelines"][n-1] and not any(ref["pipelines"][n-1]) for n in CRITICAL),"bad calibration")
check(importlib.metadata.version("cubesandbox")=="0.7.3","SDK version")
env=dict(spec["env"])
env.update(HOME="/root",TMPDIR="/tmp",USER="native55_53049",LOGNAME="native55_53049",
           GOPROXY="off",GOSUMDB="off",GOTOOLCHAIN="local",NPM_CONFIG_OFFLINE="true",
           NPM_CONFIG_UPDATE_NOTIFIER="false",NPM_CONFIG_FETCH_RETRIES="0",
           COREPACK_ENABLE_NETWORK="0",YARN_ENABLE_NETWORK="false",PIP_NO_INDEX="1",
           GIT_CONFIG_COUNT="1",GIT_CONFIG_KEY_0="safe.directory",GIT_CONFIG_VALUE_0=PROJECT,
           GIT_TERMINAL_PROMPT="0",PYTHONDONTWRITEBYTECODE="1",CI="true",REPLAY_PATH=env["PATH"])
JVM_FLAGS=("-XX:ActiveProcessorCount=2 -Xms64m -Xmx1024m -XX:+UseG1GC "
           "-XX:ParallelGCThreads=2 -XX:ConcGCThreads=1 -XX:CICompilerCount=2 "
           "-XX:-UseLargePages -XX:-UseTransparentHugePages")
if JAVA:
    env["JAVA_TOOL_OPTIONS"]=JVM_FLAGS
elif LANGUAGE=="go":
    env.update(GOMAXPROCS="2",GOFLAGS="-p=2")
    mod=(BASE/"bases"/KEY/PROJECT[1:]/"go.mod").read_text()
    selected=re.search(r"^toolchain (go[0-9.]+)$",mod,re.M)
    if selected:
        tool=f"/root/go/pkg/mod/golang.org/toolchain@v0.0.1-{selected[1]}.linux-{spec['arch']}"
        if (BASE/"bases"/KEY/tool[1:]/"bin/go").is_file():
            env.update(GOROOT=tool,PATH=tool+"/bin:"+env["PATH"])
            env["REPLAY_PATH"]=env["PATH"]
else:
    env["NODE_OPTIONS"]=(env.get("NODE_OPTIONS","")+" --require=/runner/quota.cjs").strip()
    env["YARN_OFFLINE"]="true"


class Native:
    sid=None
    def __init__(self,d):self.d=d;self.p=None;self.ctl=None
    def setup(self,payload):
        runner=self.d/"runner"
        shutil.copytree(payload,runner)
        runner.chmod(0o755)
        os.mkfifo(runner/"request",0o644)
        os.chmod(runner/"request",0o644)
        self.ctl=os.open(runner/"request",os.O_RDWR|os.O_CLOEXEC)
        self.boot(runner)
        msg=self.read(b"__REPLAY_READY__\n",90)
        if msg.strip():(self.d/"startup.log").write_bytes(msg)
        self.locate()
    def boot(self,runner):
        self.p=subprocess.Popen(["/bin/bash",HERE/"isolate.sh",BASE/"bases"/KEY,self.d,
            str(UID),"--","/bin/bash","/runner/native_loop.sh"],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,bufsize=0)
    def locate(self):
        leaf=(self.d/"cpu-name").read_text().strip()
        check(leaf.startswith("native55-") and "/" not in leaf,"invalid CPU group")
        self.cpu_leaf=localbox.CGROOT/leaf
        members=(self.cpu_leaf/"cgroup.procs").read_text().split()
        found=[]
        for m in members:
            try:
                if (Path("/proc")/m).stat().st_uid==UID and b"/runner/native_loop.sh" in (Path("/proc")/m/"cmdline").read_bytes().split(b"\0"):
                    found.append(int(m))
            except FileNotFoundError:continue
        check(len(found)==1,"missing isolated worker")
        self.pid,=found
    def read(self,end,timeout):
        deadline=timer()+timeout;data=bytearray()
        while not data.endswith(end):
            check(select.select([self.p.stdout],[],[],max(0,deadline-timer()))[0],"native receive timeout")
            part=os.read(self.p.stdout.fileno(),65536)
            if not part:
                (self.d/"process-error.log").write_bytes(data)
                raise RuntimeError("native launch failure: "+data[-260:].decode(errors="replace"))
            data+=part
            if data.endswith(b"\n") and b"__REPLAY_FINISHED__" in data[-28:] and not data.endswith(end):
                (self.d/"process-error.log").write_bytes(data)
                raise RuntimeError("worker error: "+data[-260:].decode(errors="replace"))
        return bytes(data[:-len(end)])
    def call(self,op):
        os.write(self.ctl,(str(op)+"\n").encode())
        data=self.read(b"\n__REPLAY_FINISHED__0\n",320)
        return data.decode(errors="replace")
    def affinity(self):
        return observer.cpu_state(Path("/proc")/str(self.pid),self.cpu_leaf)
    def cleanup(self):
        if self.p:
            if self.p.poll() is None:
                os.write(self.ctl,b"quit\n")
                try:self.p.wait(timeout=12)
                except subprocess.TimeoutExpired:self.p.terminate();self.p.wait(timeout=15)
            (self.d/"shutdown.log").write_bytes(self.p.stdout.read())
        if self.ctl is not None:os.close(self.ctl)
        if self.p and hasattr(self,"pid"):check(self.p.returncode==0,"worker cleanup rc")
        req=self.d/"runner"
        if req.exists():shutil.rmtree(req)
        return {}


class Container(Native):
    def boot(self,runner):
        base=BASE/"bases"/KEY
        self.name="quota-replay-"+secrets.token_hex(10)
        self.id_file=self.d/"cid"
        self.image=spec["config_digest"]
        inspect=subprocess.check_output(["docker","image","inspect","--format","{{.Id}}",self.image],text=True).strip()
        check(inspect==self.image,"container image mismatch")
        argv=["docker","run","--pull=never","--runtime=runc","--network=none",
              "--name",self.name,"--cidfile",str(self.id_file),"--label","bench-owner="+self.name,
              "--cpu-period=100000","--cpu-quota=200000","--memory=4g","--memory-swap=4g",
              "--pids-limit=1024","--security-opt=no-new-privileges:true","--log-driver=none",
              "--cgroupns=private","--user=0:0","--entrypoint=/bin/bash","--workdir=/"]
        for src,dst in ((runner,"/runner"),(base/PROJECT[1:],"/seed/project"),(base/"root","/seed/home")):
            check(src.is_dir() and not src.is_symlink(),"unsafe source bind")
            argv+=["--mount","type=bind,src="+str(src)+",dst="+dst+",readonly"]
        for dest in (PROJECT,"/root","/tmp"):
            argv+=["--tmpfs",dest+":rw,exec,nosuid,nodev,size=2g,mode=0755"]
        argv+=[self.image,"/runner/prepare_space.sh","","container"]
        self.p=subprocess.Popen(argv,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,bufsize=0)
    def inspect(self):
        cid=self.id_file.read_text().strip()
        check(re.fullmatch("[0-9a-f]{64}",cid),"missing complete container id")
        current=json.loads(subprocess.check_output(["docker","inspect",cid]))[0]
        check(current["Id"]==cid and current["Config"]["Labels"]["bench-owner"]==self.name,"not our container")
        return current
    def locate(self):
        obj=self.inspect()
        self.pid=obj["State"]["Pid"]
        h=obj["HostConfig"]
        mempath=observer._groups(Path("/proc")/str(self.pid))["memory"]
        check(mempath.name==obj["Id"] and (mempath/"memory.limit_in_bytes").read_text().strip()=="4294967296","container memory cgroup")
        self.mempath=mempath
        self.cpu_leaf=observer._groups(Path("/proc")/str(self.pid))["cpu"]
        check(self.cpu_leaf.name==obj["Id"],"container CPU group mismatch")
        check(obj["Image"]==self.image and obj["State"]["Running"] and self.pid>1,"unexpected Docker state")
        check(not h["CpusetCpus"] and not h["CpusetMems"] and h["CpuPeriod"]==100000 and h["CpuQuota"]==200000 and h["Runtime"]=="runc"
              and h["Memory"]==2**32 and h["NetworkMode"]=="none","Docker limits mismatch")
        save(self.d/"runtime.json",dict(image=self.image,settings={k:h[k] for k in
              ["Runtime","Memory","MemorySwap","PidsLimit","NetworkMode","CpusetCpus","CpusetMems","CpuQuota","CpuPeriod","Tmpfs"]}))
    def cleanup(self):
        try:
            if self.p and self.p.poll() is None and not hasattr(self,"pid") and self.id_file.exists():
                obj=self.inspect()
                if obj["State"]["Running"]:subprocess.run(["docker","stop","--time","3",obj["Id"]],check=True,stdout=subprocess.DEVNULL)
            super().cleanup()
        finally:
            if hasattr(self,"id_file") and self.id_file.exists():
                obj=self.inspect()
                check(not obj["State"]["Running"],"container still running")
                subprocess.run(["docker","rm",obj["Id"]],check=True,stdout=subprocess.DEVNULL)
                self.id_file.unlink()
                check(not obj["State"]["OOMKilled"],"Docker OOM kill")
        return {"oom_kill":0}

class Guest:
    def __init__(self,d):self.d=d;self.s=None;self.sid=None;self.threads=[]
    def admin(self,cmd,timeout=70):
        r=self.s.commands.run(cmd,user="root",cwd="/",timeout=timeout)
        if r.exit_code:
            (self.d/"setup-error.log").write_text(r.stderr[-1500:])
            raise RuntimeError("guest command exit "+str(r.exit_code)+": "+r.stderr[-220:])
        return r.stdout
    def setup(self,payload):
        node()
        check(not live(),"another sandbox present")
        self.box=localbox.LocalBox(self.d,POLICY,MEMS)
        start=timer()
        self.sid,ip=self.box.start(template)
        self.create_s=timer()-start
        self.identify_threads()
        self.pid=int(self.shim.name)
        # Same local guest command endpoint in both policies. No platform proxy in this timing.
        cfg=Config(api_url=API,proxy_node_ip=ip,proxy_port=49983,timeout=900)
        self.s=Sandbox(dict(sandboxID=self.sid,templateID=template),cfg)
        record_numa(self,self.d,"restored")
        stream=io.BytesIO()
        with tarfile.open(mode="w:gz",fileobj=stream) as tf:
            for f in sorted(payload.iterdir()):tf.add(f,arcname=f.name)
        self.s.files.write("/tmp/single-runner.tgz",stream.getvalue(),user="root")
        self.admin('set -eu; test ! -e /runner; mkdir -m755 /runner; tar -xzf /tmp/single-runner.tgz -C /runner; touch /runner/guest-only; /bin/bash /runner/prepare_space.sh "" sandbox')
    def identify_threads(self):
        candidates=[]
        for p in Path("/proc").glob("[0-9]*"):
            try:
                if (p/"comm").read_text().strip()!="containerd-shim":continue
                if self.sid.encode() not in (p/"cmdline").read_bytes().split(b"\0"):continue
                candidates.append(p)
            except FileNotFoundError:continue
        check(len(candidates)==1,"cannot uniquely verify own shim")
        self.shim,=candidates
        self.cpu_leaf=observer._groups(self.shim)["cpu"]
        check(self.cpu_leaf.parent==localbox.CGROOT/"cube_sandbox"/"sandbox" and self.cpu_leaf.name.isdecimal(),"expected dedicated sandbox CPU group")
        check((self.cpu_leaf/"cgroup.procs").read_text().split()==[self.shim.name],"shared sandbox quota")
        self.threads=sorted((f.read_text().strip(),int(f.parent.name)) for f in self.shim.glob("task/*/comm") if f.read_text().strip() in ("vcpu0","vcpu1"))
        check([name for name,_ in self.threads]==["vcpu0","vcpu1"],"cannot verify vCPU threads")
        parent=self.cpu_leaf
        quota=int((parent/"cpu.cfs_quota_us").read_text())
        period=int((parent/"cpu.cfs_period_us").read_text())
        if (quota,period)==(200000,100000):
            source="平台设置"
        else:
            check(quota==-1 or quota>=2*period,"platform quota narrower than two CPUs")
            source="脚本设置"
            child=parent/("quota-replay-"+self.sid)
            child.mkdir()
            self.child=child
            (child/"cpu.cfs_period_us").write_text("100000")
            (child/"cpu.cfs_quota_us").write_text("200000")
            check(self.sid.encode() in (self.shim/"cmdline").read_bytes().split(b"\0")
                  and (parent/"cgroup.procs").read_text().split()==[self.shim.name],"changed sandbox identity")
            # cgroup.procs migrates the whole thread group, including auxiliary threads.
            (child/"cgroup.procs").write_text(self.shim.name)
            self.cpu_leaf=child
        self.verify_threads("attached")
        save(self.d/"quota-source.json",dict(source=source,original_quota_us=quota,
             original_period_us=period,effective=self.affinity()))
    def verify_threads(self,phase):
        for _ in range(5):
            tids=set((self.cpu_leaf/"tasks").read_text().split())
            rows={}
            try:
                for tid in sorted(tids):
                    task=self.shim/"task"/tid
                    state=observer.cpu_state(task,self.cpu_leaf)
                    rows[tid]=dict(name=(task/"comm").read_text().strip(),
                                   **{k:state[k] for k in ("cpus","mems","quota_us","period_us")})
            except (ProcessLookupError,FileNotFoundError):
                continue
            if tids and tids==set(os.listdir(self.shim/"task"))==set((self.cpu_leaf/"tasks").read_text().split()):
                save(self.d/("threads-"+phase+".json"),rows)
                return
        raise RuntimeError("inconsistent VM thread membership")
    def affinity(self):
        check(self.sid and self.sid.encode() in (self.shim/"cmdline").read_bytes().split(b"\0"),"guest exited")
        check((self.cpu_leaf/"cgroup.procs").read_text().split()==[self.shim.name],"VM quota membership changed")
        if hasattr(self,"child"):check(not (self.child.parent/"tasks").read_text().strip(),"VM left child group")
        state=observer.cpu_state(self.shim,self.cpu_leaf)
        for name,tid in self.threads:
            thread=self.shim/"task"/str(tid)
            check((thread/"comm").read_text().strip()==name,"vCPU identity changed")
            state[name]=observer.cpu_state(thread,self.cpu_leaf)["cpus"]
        return state
    def call(self,op):
        return self.admin("exec /usr/bin/setpriv --reuid=53049 --regid=50700 --clear-groups --no-new-privs /runner/entry "+str(op),320)
    def cleanup(self):
        if not hasattr(self,"box"):return {}
        t=timer()
        try:
            self.box.close()
        finally:
            if hasattr(self,"child"):
                self.child.rmdir()
                check(not self.child.exists(),"residual VM quota")
        return dict(create_s=getattr(self,"create_s",0),destroy_s=timer()-t)

def record_numa(inst,d,phase):
    pid=inst.pid
    if phase=="maven" and not inst.sid:
        pid=observer.find_java(inst.pid)
        if not pid:return False
    data=observer.snapshot(pid,POLICY)
    data["capture"]=phase
    data["timestamp"]=time.time()
    data["process"]="VMM" if inst.sid else ("java" if phase=="maven" else "worker")
    if inst.sid:
        data["vcpu_mems"]={}
        for name,tid in inst.threads:
            fields=observer._status(inst.shim/"task"/str(tid))
            data["vcpu_mems"][name]=fields["Mems_allowed_list"]
            if fields["Mems_allowed_list"]!=MEMS:data["issues"].append("vCPU memory range changed")
    save(d/("numa-"+phase+".json"),data)
    check(not data["issues"],"NUMA "+phase+": "+str(data["issues"]))
    return True

def own_live(inst):
    boxes=live()
    # The local Cubelet path is absent from the central API on some releases.
    if inst.sid:
        inst.affinity()
        boxes.add(inst.sid)
    return boxes

def audit(inst,d,phase):
    if inst.sid:inst.verify_threads(phase)
    if phase=="before":snapshot(d/"instance.json",pid=inst.pid)
    s=inst.call(phase)
    (d/(phase+".txt")).write_text(s)
    data=dict(x.split("=",1) for x in s.splitlines() if "=" in x)
    for path in (PROJECT,"/root/.m2" if JAVA else "/root","/tmp"):
        check(data.get("mount_"+path)=="tmpfs","invalid workspace "+path)
    check(data["mem_limit"]=="4294967296" and data["head"]==spec["head"],"resource or HEAD mismatch")
    check(data["clock_sha256"]==sha(HERE/"meter"),"clock drift")
    check(data['allowed']==("0-1" if inst.sid else CPUS),"CPU list")
    if not inst.sid:check(data["allowed_mems"]==MEMS,"invalid process memory mask")
    check(data["cpu_max"]=="200000 100000","CPU quota mismatch")
    if inst.sid:check(data.get("oom_kill")=="0" and data["allowed_mems"]=="0","sandbox OOM or guest memory mask")
    if not JAVA:
        if phase=="before":
            check(data["git_status_sha256"]==hashlib.sha256(b"").hexdigest(),"initial source tree dirty")
            check(data["parallelism"]=="2" and data["runtime"] and data["deps_sha256"],"runtime mismatch")
        else:
            for name,field in (("changes.diff","patch"),("submitted.patch","artifact")):
                content=base64.b64decode(data[field+"_base64"],validate=True)
                check(content and hashlib.sha256(content).hexdigest()==data[field+"_sha256"],"invalid "+name)
                (d/name).write_bytes(content)
        return data
    if phase=="before":
        check(int(data['jar_count'])==JARS and data['settings_sha256']==spec['settings_sha256'],"JAR count or settings")
        check(("17.0.19+13" if JDBC else "21.0.11+13") in data['java_release'] and "21.0.11+13" in data["maven_jdk_release"],"JDK drift")
        if JDBC:check("/opt/bisheng-jdk-21" in data['mavenrc'],"Maven JDK")
        check(data.get("maven_runtime","").rstrip(",")=="21.0.11" and data.get("maven_version")=="3.9.16","Maven runtime version")
        check(data['first_artifacts']=="0" and data.get('first_runtime_jars','0')=="0","preexisting build output")
        check(data['git_status_sha256']==hashlib.sha256(b"").hexdigest(),"initial source tree dirty")
        for variant in ("default","maven"):
            for flag,value in {"InitialHeapSize":"67108864","MaxHeapSize":"1073741824","ActiveProcessorCount":"2",
                "ParallelGCThreads":"2","ConcGCThreads":"1","CICompilerCount":"2","UseG1GC":"true",
                "UseLargePages":"false","UseTransparentHugePages":"false"}.items():
                check(data.get(variant+'_'+flag)==value,"JVM flag mismatch "+variant+" "+flag)
    return data

def same_inputs(left,right):
    outside={"allowed","kernel","cpu_max","oom_kill","mem","allowed_mems","guest_cgroup"}
    changed=[key for key in (left.keys()|right.keys())-outside if left.get(key)!=right.get(key)]
    check(not changed,"input difference: "+str(changed))

def preflight(out,payload):
    sig=None
    for envname,cls in [("native",Native),("container",Container),("sandbox",Guest)]:
        guards()
        d=out/envname;d.mkdir()
        inst=cls(d)
        try:
            inst.setup(payload)
            save(d/'placement.json',inst.affinity())
            record_numa(inst,d,"prepared")
            sig2=audit(inst,d,'before')
            t=timer()
            probe=inst.call("probe")
            probe=decode(probe,timer()-t,0)
            check(probe["exit_code"]==1 and probe["pipeline"]==[0,1],"clock selfcheck")
            save(d/"instrument-check.json",probe)
            print(envname,"ready",sig2['identity'],sig2['allowed'],sig2.get('jar_count',sig2.get('runtime')),flush=True)
            if sig:same_inputs(sig,sig2)
            sig=sig2
        finally:
            inst.cleanup()
        check(not live(),"other sandbox")
    print("MATCHED PREPARATION, NO TRACE EXECUTED",flush=True)
    return sig

def start(monitor):
    global ref
    version=Path(os.environ["CUBE_VERSION_FILE"]).resolve(strict=True)
    inputs=dict(git_commit=experiment.revision(ROOT),workload=case,arch=arch,projects=list(manifest),
                platform=version.read_text().splitlines()[0],qemu=args.qemu,
                preflight_sha256=sha(WORK/"preflight.json"),configured_sha256=sha(INFO),
                snapshot_sha256=sha(SNAPSHOT),template=template,image_sha256=spec["digest"],
                seed_sha256=sha(REF),reference_sha256=sha(REF),trace_sha256=sha(SOURCE))
    inputs["image_ref"]=spec["image"]
    if args.mode in ("trial","measure"):
        inputs["baseline_sha256"]=sha(WORK/"approved.json")
        inputs["reference_sha256"]=sha(RAW/("calibrate-"+args.case)/"native-0/result.json")
    if args.mode!="check":
        experiment.require_previous(RAW,args.mode,args.case,inputs)
    locks=[(BASE/x).open('a') for x in ("series.lock","fleet.lock")]
    for f in locks:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
    tmpl=get(API+'/templates/'+template)
    check(tmpl["status"]=="READY" and any(x["status"]=="READY" for x in tmpl["replicas"]),"template unavailable")
    out=OUT
    out.mkdir(mode=0o700)
    monitor.start()
    snapshot(out/"before.json")
    localbox.no_local_boxes()
    quiet=check_quiet()
    save(out/"plan.json",dict(**inputs,experiment=args.experiment,mode=args.mode,policy=POLICY,allowed_mems=MEMS,case=args.case,host_kernel=os.uname().release,cpus=CPUS,quota_us=200000,period_us=100000,memory_bytes=2**32,uid=UID,gid=50700,storage="tmpfs",
         delay_scale=0,steps=STEPS,source_sha256=trace['source_sha256'],
         settings_sha256=spec.get('settings_sha256'),env=env,cache="fresh copy; OS page cache retained",quiet=quiet,
         sdk=importlib.metadata.version("cubesandbox"),
         files={x.name:sha(x) for x in HERE.iterdir() if x.is_file() and x.suffix in ('.py','.sh','.c','.cjs')}))
    if args.mode in ("trial","measure"):
        shutil.copyfile(REF,out/"seed.json")
        shutil.copyfile(RAW/("calibrate-"+args.case)/"native-0/result.json",out/"reference.json")
        ref=check_replay.reference(KEY,out)
    else:
        shutil.copyfile(REF,out/"reference.json")
    payload=prepare(out,trace,env)
    try:
        if args.mode=="check":return preflight(out,payload)
        measure(out,payload)
        return {"valid": True}
    finally:
        shutil.rmtree(payload)
        print("live after:",len(live()),flush=True)
        localbox.no_local_boxes()
        snapshot(out/"after.json",out/"before.json")
        check(not (WORK/"STOP").exists(),"STOP")



def decode(raw,wall,step):
    m=re.search(r"\n__REPLAY_METER__ ([0-9]+) (-?[0-9]+) ([0-9]+) ([0-9]+) ([0-9]+) ([0-9]+)\s*$",raw)
    check(m,"missing clock record at "+str(step))
    ns,rc,nout,nerr,offset_start,offset_end=map(int,m.groups())
    p=re.search(r"\n__REPLAY_PIPE__([0-9 ]+)\n\s*$",raw[:m.start()])
    check(p,"missing pipeline record at "+str(step))
    stdout,stderr=raw[:p.start()].rsplit("\n__REPLAY_STDERR__\n",1)
    pipe=list(map(int,p[1].split()))
    check(ns>0 and wall>=ns/1e9,"uncertain clock at "+str(step))
    return dict(step=step,seconds=ns/1e9,outer_s=wall,exit_code=rc,pipeline=pipe,timeout=False,
        wall_minus_mono_ns=[offset_start,offset_end],
        stdout=stdout,stderr=stderr,stdout_bytes=nout,stderr_bytes=nerr-len(p[0].encode()))

def guest_time(inst):
    start=time.time_ns()
    guest=int(inst.admin("date +%s%N").strip())
    end=time.time_ns()
    return dict(guest_ns=guest,host_start_ns=start,host_end_ns=end,
                offset_ns=guest-(start+end)//2,uncertainty_ns=(end-start)//2)

def guard_loop(inst,stop,event,host):
    try:
        last=sample()
        while not stop.wait(.75):
            v=sample()
            ss=own_live(inst)
            if getattr(inst,"warm_maven",False) and not getattr(inst,"page_sample",False):
                inst.page_sample=record_numa(inst,inst.d,"maven")
            v["live"]=len(ss)
            v["other"]=len(ss-({inst.sid} if inst.sid else set()))
            host.append(v)
            if v["other"] or v["mem_kib"]<55*1024**2 or v["pswpout"]!=last["pswpout"] or v["pswpin"]!=last["pswpin"]:
                event.append("other sandbox, swap-out or memory pressure")
            if busy(last,v)>8 or (BASE/"STOP").is_file() or (WORK/"STOP").is_file():
                event.append("background load or STOP")
            state=inst.affinity()
            v.update({k:state[k] for k in ("cpus","mems","period_us","quota_us","nr_periods","nr_throttled","cpu_ns")})
            last=v
            if event:return
    except Exception as e:
        event.append("monitor "+str(e)[:170])

def one(out,payload,baseline,envname,rep):
    phase=args.mode if args.mode!="measure" else ("measure" if rep else "warmup")
    d=out/(envname+"-"+str(rep));d.mkdir()
    quiet=check_quiet()
    save(d/"quiet.json",quiet)
    inst={"native":Native,"container":Container,"sandbox":Guest}[envname](d)
    print(time.strftime("%FT%T%z"),"START",envname,rep,phase,flush=True)
    epoch=time.time();launch=timer()
    record=dict(plan_sha256=sha(out/"plan.json"),policy=POLICY,environment=envname,rep=rep,phase=phase,start_epoch=epoch,storage="tmpfs",valid=False,
        instance_id=KEY,source_sha256=trace['source_sha256'],image=spec['digest'],delay_scale=0,
        steps=0,errors=[])
    rows=[];host=[];stop=threading.Event();thread=None
    try:
        inst.setup(payload)
        inst.affinity()
        record_numa(inst,d,"prepared")
        data=audit(inst,d,"before")
        same_inputs(baseline,data)
        record["artifacts"]={"input_jars":int(data["jar_count"])} if JAVA else {"deps_sha256":data["deps_sha256"]}
        check(own_live(inst)==({inst.sid} if inst.sid else set()),"other sandbox before execution")
        thread=threading.Thread(target=guard_loop,args=(inst,stop,record["errors"],host),daemon=True)
        thread.start()
        record["freq_start"]=frequencies()
        record["placement_start"]=inst.affinity()
        if inst.sid:record["guest_before"]=guest_time(inst)
        ready=sample()
        outputs=[]
        record["setup_s"]=timer()-launch
        t0=timer()
        for i in range(1,STEPS+1):
            if record["errors"]:break
            t=timer()
            inst.warm_maven=JAVA and rep==0 and i==MAVEN[0]
            raw=inst.call(i)
            inst.warm_maven=False
            end=timer()
            outputs.append((i,raw,end-t))
        record["external_s"]=end-t0 if outputs else 0.0
        done=sample()
        stop.set();thread.join()
        if inst.sid:
            a=record["guest_before"]
            b=record["guest_after"]=guest_time(inst)
            if abs(b["offset_ns"]-a["offset_ns"])>a["uncertainty_ns"]+b["uncertainty_ns"]+50000000:
                record["errors"].append("guest-host clock jump")
        record["placement_end"]=inst.affinity()
        record["freq_end"]=frequencies()
        record["host_busy_pct"]=busy(ready,done)
        record["swap_delta"]=done["pswpout"]-ready["pswpout"]+done["pswpin"]-ready["pswpin"]
        record["monitor_count"]=len(host)
        record["other_max"]=max((row["other"] for row in host),default=-1)
        save(d/"bounds.json",[ready,done])
        for i,raw,wall in outputs:
            try:row=decode(raw,wall,i)
            except Exception:
                (d/"undecoded.log").write_text(raw)
                raise
            row["action"]=trace["steps"][i-1]["action"]
            rows.append(row)
        offsets=[v for row in rows for v in row["wall_minus_mono_ns"]]
        if offsets and max(offsets)-min(offsets)>50000000:record["errors"].append("wall clock jump")
        record_numa(inst,d,"finished")
        post=audit(inst,d,"after")
        record.update(steps=len(rows),command_s=sum(x["seconds"] for x in rows),
            outer_sum_s=sum(x["outer_s"] for x in rows),
            **experiment.breakdown(case,rows),
            codes=[x["exit_code"] for x in rows],pipelines=[x["pipeline"] for x in rows],
            stdout_sizes=[x["stdout_bytes"] for x in rows],
            patch_sha256=post["patch_sha256"],artifact_sha256=post["artifact_sha256"],
            profile=post["identity"])
        if JAVA:
            record.update(classes=int(post["classes"]),runtime_jars=int(post.get("runtime_jars","0")),targetfs=post["targetfs"])
            record["artifacts"].update(classes=record["classes"],runtime_jars=record["runtime_jars"])
        errors=record["errors"]
        if len(rows)!=STEPS:errors.append("incomplete")
        if JAVA and (record["classes"]!=case["artifacts"]["classes"] or record["runtime_jars"]!=case["artifacts"]["runtime_jars"] or record["targetfs"]!="tmpfs"):errors.append("unexpected compiler output")
        if JDBC and (len(rows)<MAVEN[0] or "BUILD SUCCESS" not in rows[MAVEN[0]-1]['stdout']):errors.append("Maven did not report success")
        if JAVA and not JDBC and (record["runtime_jars"]<1 or post.get("libfs")!="tmpfs"):errors.append("OpenRefine runtime libraries")
        if not all(len(rows)>=n and rows[n-1]["pipeline"]==[0,0] for n in MAVEN):errors.append("Maven pipeline failed")
        if record["other_max"]!=0 or record["swap_delta"]!=0:errors.append("host interference")
        record["notes"]=[]
        errors.extend(check_replay.validate.compare(KEY,ref,record,record["notes"]))
        if record["notes"]:errors.append("pipeline change")
        if len(rows)==STEPS:
            # The exact source diff digest was checked above. Read the saved patch for the content check.
            patch=rows[-1]["stdout"] if JAVA else (d/"changes.diff").read_text(errors="replace")
            errors.extend(check_replay.validate.assess(KEY,rows,patch))
            if not JAVA:
                errors.extend(check_replay.timing(KEY,rows))
                if any(not rows[i-1]["stdout_bytes"] for i in CRITICAL):errors.append("empty critical output")
        check(own_live(inst)==({inst.sid} if inst.sid else set()),"other sandbox after execution")
        record['postcheck_s']=timer()-t0-record["external_s"]
    except BaseException as exc:
        record["errors"].append(type(exc).__name__+": "+str(exc)[:290])
        if not rows and "outputs" in locals():
            for i,raw,wall in outputs:
                try:rows.append(decode(raw,wall,i))
                except Exception:break
        raise
    finally:
        stop.set()
        if thread:thread.join(8)
        cleanup=timer()
        try:
            record.update(inst.cleanup())
            if envname=="native":
                record["memory_failcnt"]=int((d/'memory.failcnt').read_text())
                record["peak_bytes"]=int((d/'memory.peak').read_text())
                record["pid_limit_hits"]=int((d/'pids.events').read_text().split()[1]) if (d/'pids.events').exists() else 0
                if record["memory_failcnt"] or record["pid_limit_hits"]:record["errors"].append("resource limit")
        except BaseException as exc:
            record["errors"].append("cleanup: "+str(exc)[:170]);raise
        finally:
            record["cleanup_s"]=timer()-cleanup
            record["lifecycle_s"]=timer()-launch;record["end_epoch"]=time.time()
            record["valid"]=not record["errors"] and record["steps"]==STEPS
            save(d/"result.json",record);save(d/"host.json",host)
            with (d/"steps.jsonl").open("x") as f,(d/"commands.log").open("x") as log:
                for row in rows:
                    log.write("### step "+str(row['step'])+"\n"+row["stdout"]+"\n"+row["stderr"]+"\n")
                    f.write(json.dumps({k:v for k,v in row.items() if k not in ("action","stdout","stderr")})+"\n")
            print(time.strftime("%FT%T%z"),"END",envname,rep,record["steps"],record.get("command_s"),record.get("external_s"),record["errors"][:3],flush=True)
    if any(x in str(record["errors"]) for x in ["STOP","other sandbox","monitor","interference","pressure","resource limit"]):
        raise RuntimeError("host or observer interruption")
    return record

def measure(out,payload):
    pre=RAW/("check-"+args.case)
    baseline=json.loads((pre/"verified.json").read_text())
    check(baseline["clock_sha256"]==sha(HERE/"meter"),"timer drift")
    plan=json.loads((pre/"plan.json").read_text())
    check(plan["policy"]==POLICY and plan["case"]==args.case,"wrong preflight")
    check(plan["snapshot_sha256"]==sha(SNAPSHOT),"snapshot script changed")
    check(all(sha(HERE/f)==value for f,value in plan["files"].items()),"preflight code changed")
    orders={"calibrate":[("native",)],"trial":[ARMS],"measure":experiment.ORDERS}[args.mode]
    for rep,order in enumerate(orders):
        for name in order:
            r=one(out,payload,baseline,name,rep)
            check(r["valid"],"invalid replay")
            errors=check_replay.check(out/f"{name}-{rep}")
            check(not errors,"workload check: "+str(errors))
            check(not (WORK/"STOP").exists(),"STOP")
    print("SERIES COMPLETE",POLICY,args.case,flush=True)

if __name__=="__main__":
    RAW.mkdir(mode=0o700,exist_ok=True)
    check(not OUT.exists(),"stage already exists; use a new experiment name")
    stop=threading.Event()
    monitor=threading.Thread(target=monitor_vm,args=(stop,))
    try:verified=start(monitor)
    finally:
        stop.set()
        if monitor.ident is not None:
            monitor.join()
    check(not (WORK/"STOP").exists() and not (BASE/"STOP").exists(),"STOP")
    save(OUT/"verified.json",verified)
