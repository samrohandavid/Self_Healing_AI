"""
AI Self-Healing System  -  macOS desktop app
Monitors the Mac in real time, detects problems with machine learning
(Isolation Forest + rules), and repairs them automatically.
"""
import atexit
import collections
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import psutil
from flask import Flask, jsonify, request, send_from_directory

try:
    from sklearn.ensemble import IsolationForest
except Exception:  # app still works with rules only
    IsolationForest = None

# ----------------------------------------------------------------- settings
TEST_MODE = os.environ.get("HEALER_TEST") == "1"   # set to True to show test buttons
PORT = 5055                 # dashboard port (local only)
SERVICE_PORT = 8765         # demo "service" the healer keeps alive
INTERVAL = 2                # seconds between samples
CPU_LIMIT = 85              # % total CPU considered high
PROC_LIMIT = 90             # % of one core for a runaway process
PROC_TICKS = 5              # samples in a row before a process is "runaway"
MEM_LIMIT = 90
DISK_LIMIT = 90
MIN_TRAIN = 60              # samples before the ML model starts judging
PROTECTED = {
    "kernel_task", "launchd", "WindowServer", "Finder", "loginwindow", "Dock",
    "SystemUIServer", "Terminal", "iTerm2", "python", "Python", "AI Self-Healing",
    "Safari", "Google Chrome", "Code", "Electron", "Spotlight", "coreaudiod",
}

BASE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
app = Flask(__name__, static_folder=os.path.join(BASE, "static"), static_url_path="/static")

# ------------------------------------------------------------------- state
lock = threading.Lock()
history = collections.deque(maxlen=90)       # chart data
events = collections.deque(maxlen=60)        # log lines
S = {
    "auto_heal": False,
    "issues": [],
    "incident": None,
    "resolved": 0, "escalated": 0, "total_alerts": 0, "critical_alerts": 0,
    "anomalies": 0, "healed": 0,
    "health": 100, "risk": 0, "ml_ready": False,
    "metrics": {"cpu": 0, "mem": 0, "disk": 0, "net": 0, "procs": 0},
    "top": [],
}
burners = []                                  # CPU stress child processes
attempts = collections.defaultdict(int)       # healing attempts per issue key
streak = collections.defaultdict(int)         # consecutive ticks per process
seen_keys = set()


def now():
    return datetime.now().strftime("%I:%M:%S %p").lstrip("0")


def log(level, msg):
    events.appendleft({"t": now(), "level": level, "msg": msg})
    print(f"[{level}] {msg}", flush=True)


def notify(title, text):
    try:
        subprocess.Popen(["osascript", "-e",
                          f'display notification "{text}" with title "{title}"'])
    except Exception:
        pass


# --------------------------------------------------- the service we protect
class DemoService:
    """A tiny web service. If it dies, the healer restarts it."""
    def __init__(self):
        self.srv = None

    def start(self):
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
            def log_message(self, *a):
                pass
        self.srv = ThreadingHTTPServer(("127.0.0.1", SERVICE_PORT), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self):
        if self.srv:
            self.srv.shutdown(); self.srv.server_close(); self.srv = None

    @staticmethod
    def alive():
        try:
            socket.create_connection(("127.0.0.1", SERVICE_PORT), timeout=0.5).close()
            return True
        except OSError:
            return False


service = DemoService()


# --------------------------------------------------------------- AI engine
class Brain:
    """Learns what 'normal' looks like on this Mac, flags what isn't."""
    def __init__(self):
        self.samples = []
        self.model = None
        self.count = 0

    def feed(self, x):
        self.samples.append(x)
        self.samples = self.samples[-600:]
        self.count += 1
        if IsolationForest and len(self.samples) >= MIN_TRAIN and self.count % 30 == 0:
            self.model = IsolationForest(n_estimators=100, contamination=0.03, random_state=1)
            self.model.fit(np.array(self.samples))

    def is_anomaly(self, x):
        if self.model is None:
            return False
        return self.model.predict(np.array([x]))[0] == -1


brain = Brain()


# ---------------------------------------------------------------- helpers
def protected_pids():
    pids = {os.getpid()}
    try:
        pids.update(p.pid for p in psutil.Process().parents())
    except Exception:
        pass
    return pids


def is_protected(p):
    try:
        return (p.name() in PROTECTED or p.pid in protected_pids()
                or p.username() != psutil.Process().username() or p.pid <= 1)
    except Exception:
        return True


def top_processes(n=6):
    rows = []
    for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent"]):
        try:
            rows.append(p.info)
        except Exception:
            pass
    rows.sort(key=lambda r: r["cpu_percent"] or 0, reverse=True)
    return rows[:n]


def clean_temp():
    freed, cutoff = 0, time.time() - 86400
    root = tempfile.gettempdir()
    for name in os.listdir(root):
        path = os.path.join(root, name)
        try:
            if os.path.getmtime(path) < cutoff:
                if os.path.isfile(path):
                    freed += os.path.getsize(path); os.remove(path)
                elif os.path.isdir(path):
                    freed += sum(f.stat().st_size for f in os.scandir(path) if f.is_file())
                    shutil.rmtree(path, ignore_errors=True)
        except Exception:
            continue
    return freed


# ------------------------------------------------------------ healing
def heal(issue, manual=False):
    """Apply the safest fix first, escalate only if it keeps failing."""
    key, kind = issue["key"], issue["type"]
    attempts[key] += 1
    n = attempts[key]
    try:
        if kind == "Runaway process":
            p = psutil.Process(issue["pid"])
            if is_protected(p):
                log("warn", f"Skipped {issue['source']}: protected process")
                return False
            if n == 1:
                p.nice(10)
                log("heal", f"Lowered priority of {issue['source']} (pid {p.pid})")
            else:
                p.terminate()
                try:
                    p.wait(3)
                except psutil.TimeoutExpired:
                    p.kill()
                log("heal", f"Stopped {issue['source']} (pid {p.pid})")
        elif kind == "Service down":
            service.stop(); service.start()
            log("heal", "Restarted Demo Web Service")
        elif kind == "Disk almost full":
            freed = clean_temp()
            log("heal", f"Cleared old temp files ({freed / 1e6:.1f} MB freed)")
        elif kind == "High memory":
            if not manual:
                log("warn", "High memory: use the Heal button to free memory")
                return False
            procs = sorted(psutil.process_iter(["pid", "name", "memory_percent"]),
                           key=lambda q: q.info["memory_percent"] or 0, reverse=True)
            for q in procs:
                if not is_protected(q):
                    name = q.info["name"]
                    q.terminate()
                    log("heal", f"Stopped {name}, the biggest memory user")
                    break
        else:
            log("warn", f"{kind}: no automatic fix, monitoring")
            return False
        S["healed"] += 1
        inc = S["incident"]
        if inc and not inc.get("t_contain"):
            inc["t_contain"] = now(); inc["stage"] = 2
        return True
    except Exception as e:
        log("error", f"Healing failed: {e}")
        return False


# ------------------------------------------------------------ monitor loop
def monitor():
    last_net = psutil.net_io_counters()
    psutil.cpu_percent(None)
    calm = 0
    started = {}                                       # incident start time
    while True:
        time.sleep(INTERVAL)
        cpu = psutil.cpu_percent(None)
        mem = psutil.virtual_memory().percent
        disk = psutil.disk_usage("/").percent
        cur = psutil.net_io_counters()
        net = ((cur.bytes_recv + cur.bytes_sent) - (last_net.bytes_recv + last_net.bytes_sent)) / INTERVAL / 1024
        last_net = cur
        procs = len(psutil.pids())
        top = top_processes()

        features = [cpu, mem, net, procs]
        ml_flag = brain.is_anomaly(features) and (cpu > 50 or mem > 80)
        brain.feed(features)

        issues = []
        # runaway processes (sustained high CPU)
        live = set()
        for r in top:
            c = r["cpu_percent"] or 0
            k = ("proc", r["pid"])
            live.add(k)
            streak[k] = streak[k] + 1 if c >= PROC_LIMIT else 0
            if streak[k] >= PROC_TICKS:
                issues.append({"key": f"proc-{r['pid']}", "type": "Runaway process",
                               "source": r["name"], "pid": r["pid"],
                               "severity": "High", "detail": f"{c:.0f}% of a core"})
        for k in list(streak):
            if k not in live:
                del streak[k]
        if cpu >= CPU_LIMIT:
            issues.append({"key": "cpu", "type": "High CPU", "source": "System",
                           "severity": "High", "detail": f"{cpu:.0f}% total"})
        if mem >= MEM_LIMIT:
            issues.append({"key": "mem", "type": "High memory", "source": "System",
                           "severity": "High", "detail": f"{mem:.0f}% used"})
        if disk >= DISK_LIMIT:
            issues.append({"key": "disk", "type": "Disk almost full", "source": "Startup disk",
                           "severity": "Medium", "detail": f"{disk:.0f}% used"})
        if not service.alive():
            issues.append({"key": "svc", "type": "Service down", "source": "Demo Web Service",
                           "severity": "High", "detail": f"port {SERVICE_PORT} not answering"})
        if ml_flag and not issues:
            issues.append({"key": "ml", "type": "Unusual behaviour", "source": "AI model",
                           "severity": "Medium", "detail": "pattern differs from normal"})
            S["anomalies"] += 1

        with lock:
            # ---- alert counters
            for i in issues:
                if i["key"] not in seen_keys:
                    seen_keys.add(i["key"])
                    S["total_alerts"] += 1
                    if i["severity"] == "High":
                        S["critical_alerts"] += 1
                    log("alert", f"{i['type']}: {i['source']} ({i['detail']})")
            seen_keys.intersection_update({i["key"] for i in issues})

            # ---- incident lifecycle: detect > analyse > contain > resolve
            inc = S["incident"]
            if issues and inc is None:
                S["incident"] = inc = {"stage": 0, "t_detect": now(), "t_analysis": None,
                                       "t_contain": None, "t_resolve": None}
                started["t"] = time.time()
                notify("AI Self-Healing", f"Detected: {issues[0]['type']}")
            elif inc:
                if issues:
                    calm = 0
                    if inc["stage"] == 0:
                        inc["t_analysis"] = now(); inc["stage"] = 1
                        log("info", "Analysing root cause: " + ", ".join(i["type"] for i in issues))
                    if S["auto_heal"]:
                        for i in issues:
                            if i["key"] != "ml" and attempts[i["key"]] < 3:
                                heal(i)
                            elif attempts[i["key"]] == 3:
                                attempts[i["key"]] += 1
                                S["escalated"] += 1
                                log("error", f"Escalated: {i['type']} needs your attention")
                                notify("AI Self-Healing", f"Needs attention: {i['type']}")
                else:
                    calm += 1
                    if calm >= 2:
                        inc["t_resolve"] = now(); inc["stage"] = 3
                        S["resolved"] += 1
                        log("ok", "Incident resolved, system back to normal")
                        S["last_incident"] = dict(inc)
                        S["incident"] = None
                        attempts.clear()
                        calm = 0

            # ---- scores
            pen = max(0, cpu - 60) * 0.8 + max(0, mem - 70) + max(0, disk - 85) \
                + 8 * len(issues)
            health = int(max(0, min(100, 100 - pen)))
            S.update(issues=issues, health=health, risk=100 - health,
                     ml_ready=brain.model is not None, top=top,
                     metrics={"cpu": cpu, "mem": mem, "disk": disk, "net": net, "procs": procs})
            history.append({"cpu": cpu, "mem": mem, "net": net})


# -------------------------------------------------------------------- API
@app.route("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.route("/api/state")
def api_state():
    with lock:
        inc = S["incident"] or S.get("last_incident")
        active_for = None
        return jsonify({**{k: v for k, v in S.items() if k != "last_incident"},
                        "incident": inc, "active": S["incident"] is not None,
                        "history": list(history), "events": list(events)[:14],
                        "test_mode": TEST_MODE})


@app.route("/api/auto", methods=["POST"])
def api_auto():
    S["auto_heal"] = bool(request.json.get("enabled"))
    log("info", "Auto-heal " + ("ON" if S["auto_heal"] else "OFF"))
    return jsonify(ok=True)


@app.route("/api/heal", methods=["POST"])
def api_heal():
    with lock:
        for i in list(S["issues"]):
            heal(i, manual=True)
    return jsonify(ok=True)


@app.route("/api/simulate", methods=["POST"])
def api_simulate():
    if not TEST_MODE:
        return jsonify(ok=False), 403
    kind = request.json.get("kind")
    if kind == "cpu":
        burners.append(subprocess.Popen(["/usr/bin/yes"], stdout=subprocess.DEVNULL))
        log("info", "TEST: started a CPU-hogging process")
    elif kind == "service":
        service.stop()
        log("info", "TEST: crashed the demo web service")
    return jsonify(ok=True)


def cleanup():
    for b in burners:
        try:
            b.terminate()
        except Exception:
            pass
    service.stop()


atexit.register(cleanup)


def run_server():
    import logging
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    app.run(host="127.0.0.1", port=PORT, threaded=True)


if __name__ == "__main__":
    service.start()
    threading.Thread(target=monitor, daemon=True).start()
    threading.Thread(target=run_server, daemon=True).start()
    log("info", "AI Self-Healing System started")
    time.sleep(1)
    try:
        import webview
        webview.create_window("AI Self-Healing System", f"http://127.0.0.1:{PORT}",
                              width=1280, height=860, min_size=(1000, 700),
                              background_color="#050b1a")
        webview.start()
    except Exception as e:
        print("Native window unavailable, opening browser:", e)
        import webbrowser
        webbrowser.open(f"http://127.0.0.1:{PORT}")
        while True:
            time.sleep(3600)
