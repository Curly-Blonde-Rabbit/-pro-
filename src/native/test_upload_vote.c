#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "upload_vote.h"
struct fixture {int clocks,engines,clock_calls,engine_calls,bad_on,bad_engine,bad_off,engine_off_error;};
static int clock_cb(void *p,int on) {
 struct fixture *f=p;f->clock_calls++;
 if(on && f->bad_on)return -5;
 if(!on && f->bad_off)return -6;
 f->clocks+=on?1:-1;assert(f->clocks>=0);return 0;
}
static int engine_cb(void *p,int on) {
 struct fixture *f=p;f->engine_calls++;
 if(on && f->bad_engine)return -7;
 f->engines+=on?1:-1;assert(f->engines>=0);
 return !on && f->engine_off_error?-8:0;
}
static struct upload_vote vote(struct fixture *f) {struct upload_vote v={f,clock_cb,engine_cb,0,0};return v;}
int main(void) {
 struct fixture f={0};struct upload_vote v=vote(&f);int i;
 assert(!upload_vote_begin(&v));assert(f.clocks==1 && f.engines==1);
 for(i=0;i<2162;i++){assert(f.clocks==1 && f.engines==1);}
 assert(!upload_vote_end(&v));assert(!f.clocks && !f.engines);puts("PASS 2162 packet session has exactly two balanced vote pairs");
 assert(!upload_vote_end(&v));assert(f.clock_calls==2 && f.engine_calls==2);puts("PASS cleanup is idempotent");
 memset(&f,0,sizeof(f));v=vote(&f);f.bad_on=1;assert(upload_vote_begin(&v)==-5 && !f.engine_calls && !f.clocks);puts("PASS failed clock enable never enables engine");
 memset(&f,0,sizeof(f));v=vote(&f);f.bad_engine=1;assert(upload_vote_begin(&v)==-7 && !f.clocks && !f.engines);puts("PASS failed engine enable releases clock");
 memset(&f,0,sizeof(f));v=vote(&f);assert(!upload_vote_begin(&v));assert(upload_vote_begin(&v)==-114);assert(!upload_vote_end(&v));puts("PASS duplicate begin rejected without duplicate votes");
 memset(&f,0,sizeof(f));v=vote(&f);assert(!upload_vote_begin(&v));f.engine_off_error=1;assert(upload_vote_end(&v)==-8 && !f.clocks);puts("PASS engine release error still releases clocks and propagates");
 memset(&f,0,sizeof(f));v=vote(&f);assert(!upload_vote_begin(&v));f.bad_off=1;assert(upload_vote_end(&v)==-6);puts("PASS clock release error propagated");
 assert(upload_vote_begin(0)==-22);v=vote(&f);v.clock=0;assert(upload_vote_begin(&v)==-22);puts("PASS invalid callback rejected");
 puts("UPLOAD_VOTE_TESTS_8_PASS");return 0;
}
