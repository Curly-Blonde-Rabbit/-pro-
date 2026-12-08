#include <stdio.h>
#include <string.h>
#include <assert.h>
#include "dlt_iris_engine.c"
struct fixture { struct dlt_iris_engine e; unsigned long long now; unsigned int latency,reads; int bad_chip,bad_tx,bad_poll,cancel,bytecount; };
static int tx(void *p,unsigned int t,unsigned int f,const unsigned char *d,unsigned int n)
{ struct fixture *x=p; x->now+=x->latency; if(x->bad_tx)return -5; return x->bytecount?(int)n:0; }
static int rd(void *p,unsigned int a,unsigned int *v)
{ struct fixture *x=p; x->reads++; x->now+=100; if(a==0xf0000230U){*v=x->bad_chip?0:0x4727a000U;return 0;} *v=x->bad_poll?0:(steps[x->e.last_step].kind==4?0x400U:steps[x->e.last_step].value);return 0; }
static int sl(void *p,unsigned int u){((struct fixture *)p)->now+=u;return 0;}
static unsigned long long now(void *p){return ((struct fixture *)p)->now;}
static int cancelled(void *p){return ((struct fixture *)p)->cancel;}
static void init(struct fixture *x,unsigned int latency,unsigned int budget)
{ memset(x,0,sizeof(*x));x->e.ops=(struct dlt_iris_ops){tx,rd,sl,now,cancelled};x->e.opaque=x;x->latency=latency;x->e.post_budget_us=budget; }
int main(void)
{
 struct fixture x;unsigned long long elapsed;unsigned int total=0,i;
 for(i=0;i<sizeof(steps)/sizeof(steps[0]);i++)if(steps[i].kind==1)total++;
 init(&x,100,0);assert(!dlt_iris_pre_lightup(&x.e));assert(!dlt_iris_post_lightup(&x.e));assert(x.e.completed_commands==total);puts("PASS fast legacy budget");
 init(&x,6000,0);assert(!dlt_iris_pre_lightup(&x.e));assert(dlt_iris_post_lightup(&x.e)==-110);assert(x.e.state==3);puts("PASS legacy budget reproduces loaded-transfer timeout");
 init(&x,6000,30000000);assert(!dlt_iris_pre_lightup(&x.e));assert(!dlt_iris_post_lightup(&x.e));assert(x.e.completed_commands==total);printf("PASS bounded 30 s budget: %u commands, simulated %llu us\n",total,x.now);
 init(&x,25000,30000000);assert(!dlt_iris_pre_lightup(&x.e));elapsed=x.now;assert(dlt_iris_post_lightup(&x.e)==-110);assert(x.now-elapsed<=30000000ULL+25000);puts("PASS stalled transfers remain bounded");
 init(&x,100,999999);assert(!dlt_iris_pre_lightup(&x.e));assert(dlt_iris_post_lightup(&x.e)==-22);puts("PASS too-small budget rejected");
 init(&x,100,45000001);assert(!dlt_iris_pre_lightup(&x.e));assert(dlt_iris_post_lightup(&x.e)==-22);puts("PASS unbounded budget rejected");
 init(&x,100,30000000);x.cancel=1;assert(dlt_iris_pre_lightup(&x.e)==-125);puts("PASS cancellation propagated");
 init(&x,100,30000000);x.bad_chip=1;assert(dlt_iris_pre_lightup(&x.e)==-22);puts("PASS wrong chip rejected");
 init(&x,100,30000000);x.bad_tx=1;assert(dlt_iris_pre_lightup(&x.e)==-5);puts("PASS transport error propagated");
 init(&x,100,30000000);x.bytecount=1;assert(!dlt_iris_pre_lightup(&x.e));assert(!dlt_iris_post_lightup(&x.e));puts("PASS byte-count transport");
 init(&x,100,30000000);x.bad_poll=1;assert(dlt_iris_pre_lightup(&x.e)==-110);assert(x.reads<=51);puts("PASS hardware readiness failure is not hidden");
 assert(dlt_iris_pre_lightup(NULL)==-22);assert(dlt_iris_post_lightup(NULL)==-22);puts("PASS null engine rejected");
 puts("ENGINE_TESTS_12_PASS");return 0;
}
