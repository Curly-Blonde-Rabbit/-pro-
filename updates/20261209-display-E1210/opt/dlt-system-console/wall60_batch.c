#define _GNU_SOURCE
#include <stdint.h>
#include <unistd.h>
#include <poll.h>
#include <sys/ioctl.h>
#include <time.h>
#include <errno.h>
#include <string.h>
struct req {uint32_t flags,n; uint64_t ids,counts,props,values,reserved,tag;};
struct event {uint32_t type,len;uint64_t tag;uint32_t sec,usec,seq,crtc;};
struct stamp {double t;uint32_t alpha, seq;};
static double mono(void){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return t.tv_sec+t.tv_nsec*1e-9;}
int batch(int fd,uint32_t plane,uint32_t prop,uint32_t crtc,uint64_t tag,
          int index,int total,double fps,double prev,struct stamp *s){
 if(fd<0||!plane||!prop||!crtc||index<0||total<1||total>400||index>=total||!(fps>0&&fps<=4)||!s)return -EINVAL;
 uint32_t count=1;uint64_t alpha=0;
 struct req r={0x201,1,(uintptr_t)&plane,(uintptr_t)&count,(uintptr_t)&prop,(uintptr_t)&alpha,0,tag};
 for(int i=0;i<8;i++){
   double now=mono(),pos=now*fps;uint64_t ix=(uint64_t)pos;
   if((int)(ix%total)!=index)return i;
   alpha=(uint64_t)((pos-ix)*255+.5);
   r.tag=tag+(uint64_t)i;
   if(ioctl(fd,_IOWR('d',0xbc,struct req),&r)<0)return -errno;
   struct pollfd p={fd,POLLIN,0};int rc;
   do{rc=poll(&p,1,350);}while(rc<0&&errno==EINTR);
   if(rc<1)return rc<0?-errno:-ETIMEDOUT;
   struct event ev;ssize_t n=read(fd,&ev,sizeof(ev));
   if(n!=sizeof(ev)||ev.len!=sizeof(ev)||ev.type!=2||ev.tag!=r.tag||(ev.crtc&&ev.crtc!=crtc))return -EPROTO;
   now=mono();s[i]=(struct stamp){now,(uint32_t)alpha,ev.seq};
   /* Normal command mode paces itself. Bound anomalously early events. */
   if(now-prev<.010){struct timespec t={0,(long)((.0166667-(now-prev))*1e9)};nanosleep(&t,0);}
   prev=now;
 }
 return 8;
}
