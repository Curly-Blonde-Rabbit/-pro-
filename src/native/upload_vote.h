/* One balanced native clock/command-engine vote for a bounded upload only.
 * Normal transfer still handles every packet, timeout and LASTCOMMAND bit.
 */
struct upload_vote {
    void *opaque;
    int (*clock)(void *, int);
    int (*engine)(void *, int);
    unsigned int clock_held, engine_held;
};
static int upload_vote_end(struct upload_vote *v)
{
    int first=0,rc;
    if(v->engine_held) {
        rc=v->engine(v->opaque,0);v->engine_held=0;
        if(rc)first=rc;
    }
    if(v->clock_held) {
        rc=v->clock(v->opaque,0);v->clock_held=0;
        if(rc && !first)first=rc;
    }
    return first;
}
static int upload_vote_begin(struct upload_vote *v)
{
    int rc;
    if(!v || !v->clock || !v->engine)return -22;
    if(v->clock_held || v->engine_held)return -114;
    rc=v->clock(v->opaque,1);if(rc)return rc;
    v->clock_held=1;
    rc=v->engine(v->opaque,1);
    if(rc){upload_vote_end(v);return rc;}
    v->engine_held=1;return 0;
}
