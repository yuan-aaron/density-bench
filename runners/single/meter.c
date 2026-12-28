// Run one frozen command under login Bash and measure it with CLOCK_MONOTONIC.
// Both environments use the same static executable. Capture before transmitting.
#define _GNU_SOURCE
#include <errno.h>
#include <sys/prctl.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <signal.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#include <sys/stat.h>
#include <sys/vfs.h>
static void fail(const char *s) { perror(s); exit(125); }
static long long ns(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC,&t)) fail("clock");
    return 1000000000LL*t.tv_sec+t.tv_nsec;
}
static long long wall_offset(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_REALTIME,&t)) fail("wall clock");
    return 1000000000LL*t.tv_sec+t.tv_nsec-ns();
}
static void transmit(FILE *fp) {
    char buf[16384]; size_t n;
    rewind(fp);
    while ((n=fread(buf,1,sizeof buf,fp))) {
        if (fwrite(buf,1,n,stdout)!=n) fail("write output");
    }
    if (ferror(fp)) fail("read output");
}
int main(int argc,char **argv) {
    if(argc!=2 || getuid()!=53049 || geteuid()!=53049 || getgid()!=50700) return 125;
    struct statfs a,b;
    if(statfs("/testbed",&a) || statfs("/tmp",&b) || a.f_type!=0x01021994 || b.f_type!=a.f_type) return 125;
    // Limit THP to this process tree only, independent of host defaults.
    if (prctl(PR_SET_THP_DISABLE,1,0,0,0) || prctl(PR_GET_THP_DISABLE,0,0,0,0)!=1) fail("disable THP");
    umask(0022);
    FILE *src=fopen(argv[1],"re");
    if(!src) fail("command file");
    char *cmd=NULL; size_t cap=0;
    if (getdelim(&cmd,&cap,0,src)<1) fail("read command");
    fclose(src);
    FILE *out=tmpfile(), *err=tmpfile();
    int devnull=open("/dev/null",O_RDONLY|O_CLOEXEC), status=0;
    if (!out || !err || devnull<0) fail("capture");
    long long offset_start=wall_offset();
    long long start=ns();
    pid_t p=fork();
    if(p<0) fail("fork");
    if(!p) {
        if (dup2(devnull,0)<0 || dup2(fileno(out),1)<0 || dup2(fileno(err),2)<0) _exit(126);
        fclose(out);fclose(err);
        signal(SIGPIPE,SIG_DFL);
        execl("/bin/bash","/bin/bash","-l","-c",cmd,(char *)NULL);
        _exit(127);
    }
    while(waitpid(p,&status,0)<0) if(errno!=EINTR) fail("waitpid");
    long long elapsed=ns()-start;
    long long offset_end=wall_offset();
    int rc=WIFEXITED(status)?WEXITSTATUS(status):-WTERMSIG(status);
    off_t n1=lseek(fileno(out),0,SEEK_END),n2=lseek(fileno(err),0,SEEK_END);
    if(n1<0 || n2<0) fail("size");
    transmit(out);printf("\n__REPLAY_STDERR__\n");transmit(err);
    printf("\n__REPLAY_METER__ %lld %d %lld %lld %lld %lld\n",elapsed,rc,(long long)n1,(long long)n2,offset_start,offset_end);
    return fflush(stdout)!=0;
}
