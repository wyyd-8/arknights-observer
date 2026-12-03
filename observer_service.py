"""Local observer HTTP service and its separately elevated, read-only capture worker."""
import argparse
import base64
from contextlib import closing, contextmanager
import ctypes
from functools import lru_cache, partial
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen
import webbrowser

from app_updates import Updates, portable_root
from match_archive import ARCHIVE, Archive
from protocol import ROOT
from rulesets import RULESET_VERSION, display_art, load_rules
from operation_replay import ReplayServer, replay_routes, upstream, validate_replay

PORT = 38951
FRONT = ROOT / "observer"


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


@lru_cache(maxsize=2)
def enemy_catalog(version):
    root = upstream()
    data = upstream(version) / "data/versions" / version / "enemies.json"
    return json.loads(data.read_text("utf8")), root / "public/assets"


def enemy_detail(key, version=RULESET_VERSION):
    catalog, icons = enemy_catalog(version)
    record = catalog.get(key)
    if record is None:
        return None
    icon = display_art(version, icons, f"enemy/icon/{record['iconId']}.png") if record.get("iconId") else None
    return {
        "name": record["name"], "desc": record.get("desc"), "rank": record.get("rank"),
        "applyWay": record.get("applyWay"), "flying": record.get("isFlyEnemy"),
        "stats": {k: record["stats"].get(k) for k in ("maxHp", "atk", "def", "res")},
        "abilities": [a["text"] for a in record.get("abilities") or [] if a.get("text")],
        "icon": "data:image/png;base64," + base64.b64encode(icon.read_bytes()).decode("ascii")
                if icon and icon.is_file() else None,
    }


class Capture:
    def __init__(self):
        self.lock = threading.Lock()
        self.token = None
        self.state = "idle"
        self.message = "监听未启动"
        self.segment = None
        self.hint = False
        self.last = 0

    def snapshot(self):
        with self.lock:
            limit = 120 if self.state == "starting" else 15
            if self.token and time.monotonic() - self.last > limit:
                self.finish("采集进程失去连接，可重新启动")
            return dict(state=self.state, message=self.message, segment=self.segment, hint=self.hint)

    def finish(self, message):
        self.token = self.segment = None
        self.state, self.message, self.hint = "idle", message, False

    def start(self, port):
        with self.lock:
            if self.token:
                return
            token = self.token = secrets.token_urlsafe(32)
            self.state, self.message, self.last = "starting", "正在启动采集", time.monotonic()
        def launch():
            exe = str(Path(sys.executable).with_name("pythonw.exe"))
            args = [str(Path(__file__).resolve()), "--port", str(port), "--worker", token]
            try:
                if ctypes.windll.shell32.IsUserAnAdmin():
                    subprocess.Popen([exe,*args],creationflags=subprocess.CREATE_NO_WINDOW)
                else:
                    result = ctypes.windll.shell32.ShellExecuteW(None,"runas",exe,subprocess.list2cmdline(args),str(ROOT),0)
                    if result <= 32:
                        raise OSError("未获得 Windows 采集授权")
            except OSError as exc:
                with self.lock:
                    if self.token == token:
                        self.finish(str(exc))
        threading.Thread(target=launch,daemon=True).start()

    def stop(self):
        with self.lock:
            if self.state == "starting":
                self.finish("监听已停止")
            elif self.token:
                self.state,self.message = "stopping","正在结束采集"

    def heartbeat(self, token, data):
        with self.lock:
            if not self.token or not secrets.compare_digest(self.token,token):
                raise PermissionError("采集会话已关闭")
            self.last = time.monotonic()
            if data.get("ended"):
                self.finish(data.get("message") or "监听已停止")
                return False
            if self.state == "stopping":
                return False
            self.state = "running"
            self.message = data.get("message") or "等待卫戍协议对局"
            self.segment,self.hint = data.get("segment"), bool(data.get("hint"))
            return True


def run_worker(port, token):
    from live_capture import listen
    url = f"http://127.0.0.1:{port}/api/worker"
    state = {"message":"等待卫戍协议对局", "segment":None, "hint":False}
    stop = threading.Event()
    lock = threading.Lock()
    def send():
        with lock:
            payload = json_bytes(state)
        req = Request(url,data=payload,headers={"Authorization":"Bearer "+token,"Content-Type":"application/json"})
        with urlopen(req,timeout=3) as response:
            return json.load(response)["continue"]
    def publish(action,value):
        with lock:
            if action=="status":
                state["message"] = value
            elif action=="connection":
                state["segment"] = None
            elif action=="archived":
                state["segment"] = value[0]
            elif action=="reconnect_hint":
                state["hint"] = value
    def pulse():
        failures = 0
        while not stop.wait(0.6):
            try:
                if not send():
                    break
                failures = 0
            except HTTPError:
                break
            except OSError:
                failures += 1
                if failures >= 3:
                    break
        stop.set()
    if not send():
        return
    thread = threading.Thread(target=pulse,daemon=True)
    thread.start()
    message = "监听已停止"
    try:
        listen(stop,publish)
    except Exception as exc:
        message = f"采集结束 · {exc}"
    finally:
        stop.set()
        thread.join()
        state.update(ended=True,message=message)
        try:
            send()
        except OSError:
            pass


class ReplayHost(ThreadingHTTPServer):
    def get_request(self):
        self.last_access = time.monotonic()
        return super().get_request()


class Observer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    allow_reuse_port = False

    def server_bind(self):
        if hasattr(socket,"SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        super().server_bind()

    def __init__(self, port, archive_path=ARCHIVE):
        self.archive_path = archive_path
        archive = Archive(archive_path)
        self.capture = Capture()
        self.updates = Updates(portable_root(ROOT))
        self.lifecycle = threading.Lock()
        self.restart = False
        self.replay_lock = threading.Lock()
        self.replays = {}
        with closing(archive.db):
            super().__init__(("127.0.0.1",port),Handler)
            try:
                archive.repair_commissions()
            except Exception:
                self.server_close()
                raise

    @contextmanager
    def archive(self):
        archive = Archive(self.archive_path, initialize=False)
        with closing(archive.db):
            yield archive

    def open_replay(self, game):
        key = hashlib.sha256(json_bytes(game)).digest()
        with self.replay_lock:
            if key not in self.replays:
                handler = partial(ReplayServer,routes=replay_routes(game))
                replay = ReplayHost(("127.0.0.1",0),handler)
                replay.last_access = time.monotonic()
                self.replays[key] = replay
                threading.Thread(target=replay.serve_forever,daemon=True).start()
            return f"http://127.0.0.1:{self.replays[key].server_port}/"

    def service_actions(self):
        if self.replay_lock.acquire(blocking=False):
            try:
                now = time.monotonic()
                expired = [self.replays.pop(k) for k,h in list(self.replays.items()) if now-h.last_access>43200]
            finally:
                self.replay_lock.release()
            for host in expired:
                host.shutdown()
                host.server_close()

    def server_close(self):
        self.capture.stop()
        with self.replay_lock:
            for replay in self.replays.values():
                replay.shutdown()
                replay.server_close()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def reply(self, value, mime="application/json", status=200, filename=None):
        body = value if isinstance(value,bytes) else json_bytes(value)
        self.send_response(status)
        self.send_header("Content-Type", mime if mime.startswith("image/") else mime+"; charset=utf-8")
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("X-Frame-Options","DENY")
        if filename:
            self.send_header("Content-Disposition",f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(body)

    def dispatch(self, post):
        local = f"127.0.0.1:{self.server.server_port}"
        url = urlsplit(self.path)
        if self.headers.get("Host") != local:
            raise PermissionError("仅支持本机访问")
        if post and url.path!="/api/worker" and self.headers.get("Origin")!="http://"+local:
            raise PermissionError("请在本机观察页面操作")
        if not post:
            assets = {"/":("index.html","text/html"),"/observer.css":("observer.css","text/css"),
                      "/observer.js":("observer.js","text/javascript")}
            if url.path in assets:
                name,mime = assets[url.path]
                return self.reply((FRONT/name).read_bytes(),mime)
        if url.path=="/api/health" and not post:
            return self.reply({"service":"arknights-observer"})
        if url.path=="/api/enemy" and not post:
            key = parse_qs(url.query).get("id", [""])[0]
            version = parse_qs(url.query).get("version", [RULESET_VERSION])[0]
            return self.reply(enemy_detail(key, version))
        data = {}
        if post:
            size = int(self.headers.get("Content-Length","0"))
            if not 0 <= size <= 64*1024*1024:
                raise ValueError("请求过大")
            data = json.loads(self.rfile.read(size)) if size else {}
            if not isinstance(data,dict):
                raise ValueError("请求格式错误")
        cap = self.server.capture
        if post and url.path=="/api/worker":
            return self.reply({"continue":cap.heartbeat(self.headers.get("Authorization","").removeprefix("Bearer "),data)})
        if url.path == "/api/update":
            updates = self.server.updates
            if post:
                action = data.get("action")
                if action == "install":
                    with self.server.lifecycle:
                        if cap.snapshot()["state"] != "idle":
                            raise ValueError("请先停止监听再安装更新")
                        updates.activate()
                        self.server.restart = True
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                else:
                    updates.start(action)
            return self.reply(updates.snapshot())
        if post and url.path in ("/api/start","/api/stop"):
            with self.server.lifecycle:
                if self.server.restart:
                    raise ValueError("正在重启观察台")
                if url.path.endswith("start"):
                    cap.start(self.server.server_port)
                else:
                    cap.stop()
            return self.reply(cap.snapshot())
        if post and url.path=="/api/shutdown":
            if cap.snapshot()["state"]!="idle":
                raise ValueError("请先停止监听")
            self.reply({"closed":True})
            threading.Thread(target=self.server.shutdown,daemon=True).start()
            return
        if post and url.path=="/api/open":
            return self.reply({"url":self.server.open_replay(validate_replay(data))})
        query = parse_qs(url.query)
        with self.server.archive() as archive:
            if not post and url.path=="/api/state":
                parts = [dict(row) for row in archive.db.execute("""SELECT id,game,start,last,first_round,last_round,
                         terminal,mode,checked,display_name,version FROM segments ORDER BY start,id""")]
                return self.reply({"capture":cap.snapshot(),"segments":parts})
            if post and url.path=="/api/regroup":
                if type(data.get("previous"))!=bool or type(data.get("segment"))!=int:
                    raise ValueError("请选择一个连接片段")
                archive.regroup(data["segment"],data["previous"])
                return self.reply({"ok":True})
            if url.path in ("/api/events","/api/export","/api/replay","/api/delete","/api/poster","/api/rename"):
                game = int(query.get("game",["0"])[0])
                if not archive.segments(game):
                    return self.reply({"error":"对局归属已改变，请重新选择"},status=404)
                if url.path=="/api/rename" and post:
                    archive.rename_game(game,data.get("name"))
                    return self.reply({"ok":True})
                if url.path == "/api/poster" and post:
                    kind = data.get("type")
                    if kind == "stats":
                        from stats_poster import stats_poster
                        poster = stats_poster(archive, game)
                    elif kind == "route":
                        from route_poster import render_route
                        replay = archive.poster_replay(game)
                        coverage = replay["coverage"]
                        if not coverage[-1]["terminal"]:
                            raise ValueError("全局运营路线需要已结算的对局。")
                        rounds = [replay["frames"][cp["frame"]]["round"] for cp in replay["checkpoints"]]
                        if rounds != list(range(1, coverage[-1]["to"] + 1)):
                            raise ValueError("缺少部分回合的战前检查点，无法生成全局运营路线。")
                        poster = render_route(replay)
                    elif kind == "boss":
                        from boss_poster import render_boss
                        poster = render_boss(archive.poster_replay(game))
                    else:
                        raise ValueError("请选择支持的海报类型")
                    with poster, BytesIO() as output:
                        poster.save(output, format="PNG", optimize=True)
                        return self.reply(output.getvalue(), "image/png", filename=f"arknights-{kind}-{game}.png")
                if url.path=="/api/delete" and post:
                    archive.delete_game(game,data.get("segments"),cap.snapshot()["segment"])
                    return self.reply({"deleted":game})
                if url.path=="/api/events" and not post:
                    after = int(query.get("after",["0"])[0])
                    rows = archive.db.execute("""SELECT p.id,event FROM packets p JOIN segments s ON s.id=p.segment
                         WHERE game=? AND event IS NOT NULL AND p.id>? ORDER BY p.id LIMIT 96""",(game,after))
                    enemies = load_rules(archive.read_version(game)).enemies
                    events = []
                    for ident,raw in rows:
                        event = json.loads(raw)
                        for row in event[6]:
                            seat, key, count, *flags = row
                            row[:] = [seat, enemies.get(key, key), count, flags[0] if flags else 0, key]
                        events.append([ident,event])
                    return self.reply(events)
                if url.path=="/api/export" and not post:
                    anonymous = query.get("anonymous") == ["1"]
                    filename = "arknights-anonymous.json" if anonymous else f"arknights-match-{game}.json"
                    return self.reply(archive.export(game,anonymous=anonymous),filename=filename)
                if url.path=="/api/replay" and post:
                    return self.reply({"url":self.server.open_replay(archive.export(game))})
        self.reply({"error":"接口不存在"},status=404)

    def handle_request(self, post):
        try:
            self.dispatch(post)
        except (BrokenPipeError,ConnectionResetError):
            pass
        except PermissionError as exc:
            self.reply({"error":str(exc)},status=403)
        except (ValueError,KeyError,IndexError,TypeError,AttributeError) as exc:
            self.reply({"error":str(exc)},status=400)
        except (OSError,sqlite3.Error) as exc:
            self.reply({"error":str(exc)},status=503)

    def do_GET(self):
        self.handle_request(False)

    def do_POST(self):
        self.handle_request(True)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port",type=int,default=PORT)
    parser.add_argument("--worker")
    parser.add_argument("--open",action="store_true")
    args = parser.parse_args()
    if args.worker:
        return run_worker(args.port,args.worker)
    url = f"http://127.0.0.1:{args.port}/"
    try:
        server = Observer(args.port)
    except OSError:
        with urlopen(url+"api/health",timeout=2) as reply:
            if json.load(reply).get("service")!="arknights-observer":
                raise
        if args.open:
            webbrowser.open(url)
        return
    with server:
        if args.open:
            webbrowser.open(url)
        server.serve_forever()
    if server.restart:
        launcher = server.updates.base / "launch.pyw"
        subprocess.Popen([sys.executable, str(launcher), "--port", str(args.port)], cwd=launcher.parent)


if __name__=="__main__":
    main()
