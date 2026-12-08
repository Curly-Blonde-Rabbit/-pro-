"""Full native screen, ORIGINAL module sizes, spacing, fonts and action coordinates."""
WIDTH,HEIGHT=1080,2340
CONTENT_RECT=(0,0,WIDTH,HEIGHT)
HOME_KEYS=('server','phone','wifi','bluetooth','admin','recovery','capture','overlay')
def inside(x,y):return 0<=x<WIDTH and 0<=y<HEIGHT
def home_tiles(scroll=0):
    return [(key,(40+(n%2)*512,40+(n//2)*236-scroll,488,216)) for n,key in enumerate(HOME_KEYS)]
HOME_BUTTONS=[rect for _,rect in home_tiles()]
def home_max_scroll(count=len(HOME_KEYS)):
    return max(0,40+((count-1)//2)*236+216-(HEIGHT-24))
def home_hit_test(x,y):
    if not inside(x,y):return None
    for n,(bx,by,w,h) in enumerate(HOME_BUTTONS):
        if bx<=x<bx+w and by<=y<by+h:return n
    return None
