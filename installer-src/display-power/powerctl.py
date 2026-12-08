"""Root-only display control client; commands never control SSH or the server."""
import socket,json,sys,os
def request(value):
    if os.geteuid()!=0:raise PermissionError('root required')
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
        s.settimeout(2);s.connect('/run/dlt-display-power/control.sock');s.sendall((json.dumps(value)+'\n').encode())
        result=json.loads(s.recv(2048))
    if not result.get('ok'):raise RuntimeError(result.get('error'))
    return result
if __name__=='__main__':
    if len(sys.argv)!=2 or sys.argv[1] not in ('status','sleep','wake','auto-on','auto-off'):raise SystemExit('status | sleep | wake | auto-on | auto-off')
    action=sys.argv[1]
    v={'action':action} if not action.startswith('auto-') else {'action':'configure','config':{'auto_sleep':action=='auto-on','idle_seconds':60}}
    print(json.dumps(request(v),ensure_ascii=False))
