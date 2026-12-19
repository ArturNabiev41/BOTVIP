import os, sys, subprocess, threading, secrets, collections
from fastapi import FastAPI, Depends, HTTPException, Form
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials

PASSWORD = os.environ.get("APP_PASSWORD", "")
DEFAULT_URL = os.environ.get("STREAM_URL", "")
AUTOSTART = os.environ.get("AUTOSTART", "0") == "1"

app = FastAPI()
security = HTTPBasic()
logs = collections.deque(maxlen=300)
state = {"proc": None, "url": DEFAULT_URL}
lock = threading.Lock()


def auth(c: HTTPBasicCredentials = Depends(security)):
    if not PASSWORD:
        raise HTTPException(503, "Задай секрет APP_PASSWORD в настройках Space")
    if not secrets.compare_digest(c.password.encode(), PASSWORD.encode()):
        raise HTTPException(401, headers={"WWW-Authenticate": "Basic"})


def pump(p):
    for line in p.stdout:
        logs.append(line.rstrip())
    logs.append("— процесс завершён —")


def start(url):
    with lock:
        p = state["proc"]
        if p and p.poll() is None:
            return
        state["url"] = url
        logs.append(f"— запуск: {url} —")
        p = subprocess.Popen([sys.executable, "-u", "watcher.py", url],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        state["proc"] = p
        threading.Thread(target=pump, args=(p,), daemon=True).start()


def stop():
    with lock:
        p = state["proc"]
        if p and p.poll() is None:
            p.kill()
            logs.append("— остановлено вручную —")


def running():
    p = state["proc"]
    return bool(p and p.poll() is None)


@app.on_event("startup")
def _boot():
    if AUTOSTART and DEFAULT_URL:
        start(DEFAULT_URL)


@app.post("/start")
def r_start(url: str = Form(...), _=Depends(auth)):
    if url.strip():
        start(url.strip())
    return JSONResponse({"ok": True})


@app.post("/stop")
def r_stop(_=Depends(auth)):
    stop()
    return JSONResponse({"ok": True})


@app.get("/status")
def r_status(_=Depends(auth)):
    return {"running": running(), "url": state["url"], "log": "\n".join(list(logs)[-80:])}


PAGE = """<!doctype html><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Watcher</title>
<style>
body{font-family:system-ui;margin:0;padding:16px;background:#111;color:#eee}
input{width:100%;box-sizing:border-box;padding:12px;font-size:16px;border-radius:8px;border:1px solid #444;background:#222;color:#eee}
button{padding:14px;font-size:17px;border:0;border-radius:8px;width:49%;color:#fff}
#go{background:#2a7}#no{background:#c44}
#st{font-size:20px;margin:12px 0}
pre{background:#000;padding:10px;border-radius:8px;font-size:12px;white-space:pre-wrap;height:50vh;overflow:auto}
</style>
<h2>Watcher</h2>
<input id=u placeholder="Ссылка на стрим Twitch">
<p id=st>…</p>
<button id=go>▶ Старт</button> <button id=no>■ Стоп</button>
<pre id=log></pre>
<script>
const $=id=>document.getElementById(id);
async function refresh(){
  try{const r=await fetch('/status');const d=await r.json();
  $('st').textContent=d.running?'🟢 Работает':'🔴 Остановлен';
  if(!$('u').value&&d.url)$('u').value=d.url;
  const l=$('log');const bottom=l.scrollTop+l.clientHeight>=l.scrollHeight-20;
  l.textContent=d.log;if(bottom)l.scrollTop=l.scrollHeight;}catch(e){$('st').textContent='нет связи'}
}
$('go').onclick=async()=>{await fetch('/start',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:'url='+encodeURIComponent($('u').value)});refresh()};
$('no').onclick=async()=>{await fetch('/stop',{method:'POST'});refresh()};
refresh();setInterval(refresh,3000);
</script>"""


@app.get("/", response_class=HTMLResponse)
def index(_=Depends(auth)):
    return PAGE
