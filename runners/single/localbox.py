"""Per-instance placement for local Cubelet. No change to any active daemon or template."""
import json, os, re, shlex, subprocess, time
from pathlib import Path

SHIM=Path("/usr/local/bin/containerd-shim-cube-rs")
CGROOT=Path("/sys/fs/cgroup/cpu")
def require(ok,reason):
    if not ok: raise RuntimeError(reason)

def command(args,**kwargs):
    return subprocess.run(args,capture_output=True,timeout=65,**kwargs)

def boxes():
    r=command(["cubecli","cubebox","sandboxes","--no-trunc"])
    require(r.returncode==0,"cannot list local sandboxes")
    return r.stdout.decode(errors="replace")

def active_ids():
    # Check the dedicated Cubelet CPU groups between the full CLI inventories.
    root=CGROOT/"cube_sandbox"/"sandbox"
    require(root.is_dir(),"missing Cubelet groups")
    ids=set()
    for group in (*root.glob("*/cgroup.procs"), *root.glob("*/quota-replay-*/cgroup.procs")):
        for pid in group.read_text().split():
            argv=(Path("/proc")/pid/"cmdline").read_bytes().split(b"\0")
            candidates=[a for a in argv if re.fullmatch(rb"[0-9a-f]{32}",a)]
            require(len(candidates)==1,"unknown local sandbox process")
            ids.add(candidates[0].decode())
    return ids

def no_local_boxes():
    listing=boxes().splitlines()
    require(len([s for s in listing if s.strip() and not s.lstrip().startswith("SANDBOX")])==0,
            "other local sandbox present")

def template_request(template):
    c=command(["cubemastercli","-a","localhost","template","render","--template-id",template,"--json"])
    require(c.returncode==0,"template render failed")
    meta=json.loads(c.stdout)
    req=meta["cubelet_request"]
    require(meta["ret"]["ret_code"]==200 and req["annotations"]["cube.master.appsnapshot.template.id"]==template
            and "cube.master.appsnapshot.create" not in req["annotations"],"require existing snapshot")
    require(len(req["containers"])==1 and req["containers"][0]["resources"]=={"cpu":"2000m","mem":"4096Mi"},
            "unexpected CPU/memory configuration")
    require(req["instance_type"]=="cubebox" and req["namespace"]=="default","unexpected template type")
    req["cube_network_config"]={"allow_internet_access":False}
    return req

class LocalBox:
    def __init__(self,d,policy,mems):
        self.d=Path(d).resolve()
        require(self.d.stat().st_uid==0 and not self.d.stat().st_mode & 0o022,"unsafe request directory")
        require(policy=="quota","invalid policy")
        self.policy=policy
        self.mems=mems
        self.launcher=self.d/"start-local-shim.sh"
        self.marker=self.d/"before-vmm.txt"
        self.sid=None
    def start(self,template):
        req=template_request(template)
        require(not active_ids(),"other local sandbox")
        require(SHIM.resolve().is_file() and SHIM.stat().st_uid==0 and not SHIM.stat().st_mode & 0o022,"unexpected shim")
        before=(
            'set -eu\n'
            '{ printf "entry %s " "$(/usr/bin/date +%s.%N)"; '
            "awk '/^(Cpus_allowed_list|Mems_allowed_list):/{printf \"%s \",$2}' /proc/self/status; "
            "awk 'NR==1{print $2;exit}' /proc/self/numa_maps; } >>"+shlex.quote(str(self.marker))+"\n"
            'exec '+str(SHIM)+' "$@"')
        launcher=('#!/bin/bash\nset -eu\numask 022\n'
                  'exec /bin/bash -c '+shlex.quote(before)+' -- "$@"\n')
        with self.launcher.open("x") as h:h.write(launcher)
        self.launcher.chmod(0o700)
        req["annotations"]["cubelet.internal.param/runtime-path"]=str(self.launcher)
        # Keep the rendered template in RAM and discard CLI messages containing its contents.
        fd=os.memfd_create("quota-replay")
        try:
            os.write(fd,json.dumps(req).encode());os.lseek(fd,0,0)
            rc=command(["cubecli","cubebox","create","--rm=false","/proc/self/fd/"+str(fd)],pass_fds=(fd,))
        finally:os.close(fd)
        lines=rc.stderr.splitlines()+rc.stdout.splitlines()
        response=next((json.loads(x.split(b"rspesponse: ",1)[1]) for x in lines if b"create sandbox rspesponse: " in x),None)
        require(response is not None,"missing Cubelet response")
        code=response["ret"]["ret_code"]
        require(code==200,"Cubelet create rc "+str(code))
        self.sid=response["sandboxID"]
        require(re.fullmatch("[0-9a-f]{32}",self.sid),"invalid sandbox id")
        require(rc.returncode==0 and response.get("sandboxIP"),"incomplete local creation")
        require(active_ids()=={self.sid},"unexpected local inventory")
        require(any(x["container_port"]==49983 for x in response["port_mappings"]),"no own command endpoint")
        require(self.marker.is_file(),"missing restore-time memory policy")
        marker=self.marker.read_text().splitlines()
        require(marker and all(row.split()[2:]==["0-383",self.mems,"default"] for row in marker),"policy before VMM failed")
        (self.d/"restore-proof.json").write_text(json.dumps({"pre_exec":marker,"created_at":time.time(),
            "mode":self.policy,"before_vm_verified":True,"allow_internet_access":False,"port":49983,
            "resources":req["containers"][0]["resources"]},indent=2))
        return self.sid,response["sandboxIP"]
    def close(self):
        if self.sid:
            require(re.fullmatch("[0-9a-f]{32}",self.sid),"bad cleanup identity")
            if self.sid in active_ids() or self.sid in boxes():
                # Only the complete ID returned by THIS invocation, never a prefix or bulk operation.
                c=command(["cubecli","unsafe","destroy",self.sid])
                require(c.returncode==0,"Cubelet cleanup failed")
            for _ in range(30):
                if self.sid not in active_ids():break
                time.sleep(.3)
            require(self.sid not in active_ids(),"sandbox remained after disposal")
        if self.launcher.is_file():self.launcher.unlink()
