#!/usr/bin/env python3
# NVR 回放界面（Flask）— /data/nvr/web/app.py，监听 0.0.0.0:8081
import hashlib
import json
import os
import re
import secrets
import subprocess
import threading
import time
from datetime import datetime, timedelta
from functools import wraps

from flask import (Flask, Response, abort, jsonify, redirect,
                   render_template, request, send_file, session, url_for)

BASE = os.environ.get("NVR_BASE", "/data/nvr")   # 本地验证可用环境变量覆盖
REC = os.path.join(BASE, "recordings")
CACHE = os.path.join(BASE, "webcache")
ETC = os.path.join(BASE, "etc")
LOGS = os.path.join(BASE, ".logs")
CAMERAS_FILE = os.path.join(ETC, "cameras.list")
SETTINGS = os.path.join(ETC, "web.json")
CACHE_LIMIT = 20 * 1024**3  # 20G
SNAP_TTL = 2.0              # 快照缓存有效期（秒）
SNAP_DIR = os.path.join(CACHE, "snap")
_media_locks = {}
_MEDIA_LOCKS_GUARD = threading.Lock()
_snap_locks = {}            # 快照抓帧锁（按摄像头）

# /live 流看门狗：客户端异常断开时 werkzeug 可能不及时关闭生成器，
# 由看门狗按"最近一次成功下发数据"时间兜底回收 ffmpeg，避免残留进程占相机会话
_streams = {}               # proc -> 最近成功下发时间戳
_STREAMS_LOCK = threading.Lock()


def _stream_janitor():
    while True:
        time.sleep(15)
        now = time.time()
        with _STREAMS_LOCK:
            dead = [p for p, ts in _streams.items() if now - ts > 25]
            for p in dead:
                _streams.pop(p, None)
        for p in dead:
            try:
                if p.poll() is None:
                    p.kill()
                p.wait(timeout=3)
            except Exception:
                pass


threading.Thread(target=_stream_janitor, daemon=True).start()

app = Flask(__name__)


# ===== 访问令牌验证（frp 外网暴露场景） =====
def _access_token():
    try:
        return load_settings().get("access_token", "")
    except Exception:
        return ""


def _via_frp(ip):
    """是否来自 frp 隧道入口：frpc 以 127.0.0.1 回连本机 8081。
    只有公网入口需要令牌；直连（内网任意网段、经代理/NAT 转发）走原有密码登录。"""
    try:
        import ipaddress
        return ipaddress.ip_address(ip).is_loopback
    except ValueError:
        return False


@app.before_request
def _require_token():
    if request.path.startswith("/static/"):
        return None
    tok = _access_token()
    if not tok:
        return None  # 未配置令牌则不启用
    if not _via_frp(request.remote_addr or ""):
        return None  # 非 frp 入口（内网直连）不做令牌校验，仍受登录密码保护
    provided = (request.headers.get("X-Access-Token", "")
                or request.args.get("token", "")
                or request.cookies.get("nvr_token", ""))
    if provided != tok:
        abort(401, description="访问令牌缺失或不正确：请在 URL 后附加 ?token=<访问令牌> 打开")
    if request.method == "GET" and request.args.get("token") == tok:
        resp = redirect(request.path)
        resp.set_cookie("nvr_token", tok, max_age=90 * 24 * 3600,
                        httponly=True, samesite="Lax")
        return resp
    return None


def load_settings():
    with open(SETTINGS, encoding="utf-8") as f:
        return json.load(f)


def save_settings(d):
    tmp = SETTINGS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, SETTINGS)


def init_settings():
    if os.path.exists(SETTINGS):
        return None
    pwd = secrets.token_urlsafe(9)
    data = {
        "user": "admin",
        "password_hash": _hash(pwd),
        "secret_key": secrets.token_hex(32),
        "created": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    os.makedirs(ETC, exist_ok=True)
    with open(SETTINGS, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.chmod(SETTINGS, 0o600)
    pf = os.path.join(ETC, "WEB_PASSWORD.txt")
    with open(pf, "w", encoding="utf-8") as f:
        f.write(f"用户名: admin\n初始密码: {pwd}\n登录后请立即修改密码。\n")
    os.chmod(pf, 0o600)
    return pwd


from werkzeug.security import check_password_hash, generate_password_hash


def _hash(p):
    return generate_password_hash(p)


def check_password(p, h):
    return check_password_hash(h, p)


app.secret_key = load_settings()["secret_key"] if os.path.exists(SETTINGS) else "boot"


DEFAULT_SUB_URL = "rtsp://admin:{pw}@<CAM_IP_PREFIX>.{cam}:554/Streaming/Channels/102"
DEFAULT_MAIN_URL = "rtsp://admin:{pw}@<CAM_IP_PREFIX>.{cam}:554/Streaming/Channels/101"
CAM_HEADER = (
    "# NVR 摄像头配置：<尾号> <密码> <子码流URL> <主码流URL> <备注>\n"
    "# 以 # 开头的行表示未启用；URL 用 - 表示留空（走默认模板）；"
    "密码用 - 表示空；URL 支持 {cam}/{pw} 占位符\n"
)


def _token(s):
    return "" if s in ("", "-") else s


def parse_cameras():
    """读取 cameras.list，返回 [{num,pw,sub,main,note,enabled}]。
    兼容旧的两列格式（无 sub/main/note 时自动走默认模板）。"""
    rows = []
    try:
        with open(CAMERAS_FILE, encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if not s:
                    continue
                enabled = True
                if s.startswith("#"):
                    s = s[1:].strip()
                    if not s or not s.split()[0].isdigit():
                        continue          # 说明性注释，不是摄像头条目
                    enabled = False
                parts = s.split(None, 4)
                if len(parts) < 2 or not parts[0].isdigit():
                    continue
                rows.append({
                    "num": parts[0],
                    "pw": _token(parts[1]),
                    "sub": _token(parts[2]) if len(parts) > 2 else "",
                    "main": _token(parts[3]) if len(parts) > 3 else "",
                    "note": parts[4] if len(parts) > 4 else "",
                    "enabled": enabled,
                })
    except OSError:
        pass
    return rows


def cam_numbers():
    return sorted(r["num"] for r in parse_cameras() if r["enabled"])


FNAME_RE = re.compile(r"^\d{8}-\d{6}\.mkv$")


def _cam_cfg(cam):
    for r in parse_cameras():
        if r["num"] == cam and r["enabled"]:
            return r
    return None


def _cam_pw(cam):
    """兼容旧调用：从 cameras.list（0600）取摄像头 RTSP 密码"""
    r = _cam_cfg(cam)
    return r["pw"] if r else None


def resolve_url(tpl, num, pw, main=False):
    """按模板生成完整 RTSP 地址：{cam}=尾号，{pw}=密码；留空走默认模板"""
    raw = tpl or (DEFAULT_MAIN_URL if main else DEFAULT_SUB_URL)
    return raw.replace("{cam}", num).replace("{pw}", pw)


def cam_stream_urls(r):
    return {
        "sub": resolve_url(r["sub"], r["num"], r["pw"]),
        "main": resolve_url(r["main"], r["num"], r["pw"], main=True),
    }


def write_cameras(rows):
    """原子写入 cameras.list（0600）并留带时间戳备份"""
    lines = [CAM_HEADER.rstrip("\n")]
    for r in rows:
        def cell(v):
            return str(v).replace(" ", "_") if str(v) else "-"
        line = " ".join((r["num"], cell(r["pw"]), cell(r["sub"]), cell(r["main"])))
        note = r.get("note", "").strip()
        if note:
            line += " " + note
        if not r.get("enabled", True):
            line = "# " + line
        lines.append(line)
    tmp = CAMERAS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(tmp, 0o600)
    if os.path.exists(CAMERAS_FILE):
        import shutil
        bak = CAMERAS_FILE + ".bak-" + datetime.now().strftime("%Y%m%d-%H%M%S")
        shutil.copy2(CAMERAS_FILE, bak)
        os.chmod(bak, 0o600)
    os.replace(tmp, CAMERAS_FILE)


def login_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        if not session.get("auth"):
            if request.path.startswith("/api/"):
                return jsonify({"ok": False, "error": "未登录"}), 401
            return redirect(url_for("login"))
        return fn(*a, **kw)
    return wrapper


def disk_info():
    st = os.statvfs(REC)
    total = st.f_blocks * st.f_frsize
    free = st.f_bavail * st.f_frsize
    used = (st.f_blocks - st.f_bfree) * st.f_frsize
    return {
        "total": total, "used": used, "free": free,
        "pct": round(used * 100 / total, 1) if total else 0,
        "quota_days": 3,
        "retention_days": 2,
    }


def health_info():
    try:
        with open(os.path.join(LOGS, "health.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def seg_count(cam):
    d = os.path.join(REC, f"cam-{cam}")
    try:
        return len([x for x in os.listdir(d) if x.endswith(".mkv")])
    except FileNotFoundError:
        return 0


# ---------------- 路由 ----------------
@app.route("/login", methods=["GET", "POST"])
def login():
    s = load_settings()
    if request.method == "POST":
        if (request.form.get("user") == s["user"]
                and check_password(request.form.get("password", ""), s["password_hash"])):
            session["auth"] = True
            session.permanent = True
            return redirect(url_for("index"))
        return render_template("login.html", error="用户名或密码错误")
    if session.get("auth"):
        return redirect(url_for("index"))
    return render_template("login.html", error=None)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@login_required
def index():
    return render_template("index.html", iface_note="<NIC>")


def _rec_states(cams):
    """一次 systemctl 调用批量取各路录制单元状态，返回 {cam: active|inactive|failed...}"""
    units = [f"nvr-rec@{n}" for n in cams]
    try:
        r = subprocess.run(["systemctl", "is-active"] + units,
                           capture_output=True, text=True, timeout=15)
        vals = r.stdout.split()
    except Exception:
        vals = ["unknown"] * len(units)
    if len(vals) != len(units):
        vals = (vals + ["unknown"] * len(units))[:len(units)]
    return dict(zip(cams, vals))


@app.route("/api/overview")
@login_required
def api_overview():
    nums = cam_numbers()
    recs = _rec_states(nums)
    cams = []
    h = health_info()
    for n in nums:
        st = h.get(f"cam-{n}", {})
        cams.append({
            "cam": n, "state": st.get("state", "unknown"),
            "age_sec": st.get("age_sec"), "last": st.get("last", ""),
            "segments": seg_count(n), "rec": recs.get(n, "unknown"),
        })
    return jsonify({"ok": True, "disk": disk_info(), "cams": cams,
                    "now": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})


BIG_DIR = os.path.join(CACHE, "snap", "big")
BIG_TTL = 2.0


def _big_snapshot(cam, pw):
    """全屏放大用：主码流抓帧，清晰度远高于子码流；失败返回 None 由调用方回退"""
    cfg = _cam_cfg(cam) or {}
    main_url = resolve_url(cfg.get("main"), cam, pw, main=True)
    os.makedirs(BIG_DIR, exist_ok=True)
    dst = os.path.join(BIG_DIR, f"{cam}.jpg")
    try:
        if (time.time() - os.path.getmtime(dst)) < BIG_TTL:
            return send_file(dst, mimetype="image/jpeg", max_age=0)
    except OSError:
        pass
    with _MEDIA_LOCKS_GUARD:
        lock = _snap_locks.setdefault(cam + "-big", threading.Lock())
    if lock.acquire(blocking=False):
        try:
            try:
                if time.time() - os.path.getmtime(dst) < BIG_TTL:
                    return send_file(dst, mimetype="image/jpeg", max_age=0)
            except OSError:
                pass
            tmp = dst + ".tmp"
            try:
                rc = subprocess.run(
                    ["ffmpeg", "-nostdin", "-y", "-v", "error",
                     "-rtsp_transport", "tcp", "-timeout", "15000000",
                     "-i", main_url,
                     "-frames:v", "1", "-vf", "scale=1920:-2", "-q:v", "4",
                     "-f", "image2", tmp],
                    capture_output=True, timeout=15).returncode
            except subprocess.TimeoutExpired:
                rc = 124
            if rc == 0 and os.path.getsize(tmp) > 0:
                os.replace(tmp, dst)
            else:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        finally:
            lock.release()
    if os.path.isfile(dst):
        return send_file(dst, mimetype="image/jpeg", max_age=0)
    return None


@app.route("/snapshot/<cam>")
@login_required
def snapshot(cam):
    """实时预览·图片方案：RTSP 抓单帧，SNAP_TTL 内复用缓存；
    抓帧锁被占用时直接回旧图，保证轮询请求永不排队堆积
    ?big=1 时优先用主码流抓帧（全屏放大用），失败回退子码流"""
    if cam not in cam_numbers():
        abort(404)
    cfg = _cam_cfg(cam)
    pw = cfg["pw"]
    sub_url = cam_stream_urls(cfg)["sub"]
    if request.args.get("big"):
        r = _big_snapshot(cam, pw)
        if r is not None:
            return r
    os.makedirs(SNAP_DIR, exist_ok=True)
    dst = os.path.join(SNAP_DIR, f"{cam}.jpg")
    try:
        fresh = (time.time() - os.path.getmtime(dst)) < SNAP_TTL
    except OSError:
        fresh = False
    if not fresh:
        with _MEDIA_LOCKS_GUARD:
            lock = _snap_locks.setdefault(cam, threading.Lock())
        if lock.acquire(blocking=False):
            try:
                try:  # 等锁期间可能已被刷新
                    if time.time() - os.path.getmtime(dst) < SNAP_TTL:
                        return send_file(dst, mimetype="image/jpeg", max_age=0)
                except OSError:
                    pass
                tmp = dst + ".tmp"
                try:
                    rc = subprocess.run(
                        ["ffmpeg", "-nostdin", "-y", "-v", "error",
                         "-rtsp_transport", "tcp", "-timeout", "15000000",
                         "-i", sub_url,
                         "-frames:v", "1", "-q:v", "4",
                         "-f", "image2", tmp],   # .tmp 后缀需显式指定输出格式
                        capture_output=True, timeout=15).returncode
                except subprocess.TimeoutExpired:
                    rc = 124
                if rc == 0 and os.path.getsize(tmp) > 0:
                    os.replace(tmp, dst)
                else:
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
            finally:
                lock.release()
    if os.path.isfile(dst):
        return send_file(dst, mimetype="image/jpeg", max_age=0)
    abort(503, description="抓帧失败（设备可能离线）")


@app.route("/live/<cam>")
@login_required
def live(cam):
    """实时预览·视频流方案：按需拉 102 子码流转封装 fMP4 边转边推，
    客户端断开时自动杀掉 ffmpeg，无残留"""
    if cam not in cam_numbers():
        abort(404)
    cfg = _cam_cfg(cam)
    pw = cfg["pw"]
    sub_url = cam_stream_urls(cfg)["sub"]
    cmd = ["ffmpeg", "-nostdin", "-y", "-v", "error",
           "-rtsp_transport", "tcp", "-timeout", "15000000",
           "-i", sub_url,
           "-map", "0:v:0", "-map", "0:a:0?",
           "-c:v", "copy", "-c:a", "aac", "-b:a", "64k",
           "-movflags", "frag_keyframe+empty_moov+default_base_moof",
           "-f", "mp4", "pipe:1"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)
    with _STREAMS_LOCK:
        _streams[proc] = time.time()

    def _kill():
        with _STREAMS_LOCK:
            _streams.pop(proc, None)
        try:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=3)
        except Exception:
            pass
        try:
            proc.stdout.close()
        except Exception:
            pass

    def gen():
        fd = proc.stdout.fileno()
        try:
            while True:
                try:
                    chunk = os.read(fd, 65536)   # os.read 有多少返多少，不会等满 64KB
                except OSError:
                    break
                if not chunk:
                    break
                with _STREAMS_LOCK:
                    _streams[proc] = time.time()
                yield chunk
        finally:
            _kill()

    resp = Response(gen(), mimetype="video/mp4", direct_passthrough=True)
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Accel-Buffering"] = "no"
    resp.call_on_close(_kill)          # 客户端正常/异常断开时回收
    return resp


@app.route("/api/rec/<cam>/<action>", methods=["POST"])
@login_required
def api_rec(cam, action):
    """启停录制：cam 为单路尾号或 all；action 为 start|stop|restart"""
    if action not in ("start", "stop", "restart"):
        abort(400)
    nums = cam_numbers()
    if cam == "all":
        targets = nums
    elif cam in nums:
        targets = [cam]
    else:
        abort(404)
    results = {}
    for n in targets:
        try:
            subprocess.run(["systemctl", action, f"nvr-rec@{n}"],
                           capture_output=True, text=True, timeout=60)
            time.sleep(0.2)
            r = subprocess.run(["systemctl", "is-active", f"nvr-rec@{n}"],
                               capture_output=True, text=True, timeout=10)
            results[n] = r.stdout.strip()
        except Exception as e:
            results[n] = f"error:{e}"
    return jsonify({"ok": True, "action": action, "state": results})


@app.route("/cam/<cam>")
@login_required
def cam_page(cam):
    if cam not in cam_numbers():
        abort(404)
    date = request.args.get("date") or datetime.now().strftime("%Y%m%d")
    if not re.match(r"^\d{8}$", date):
        abort(400)
    d = os.path.join(REC, f"cam-{cam}")
    files = []
    try:
        for fn in os.listdir(d):
            if FNAME_RE.match(fn) and fn.startswith(date):
                p = os.path.join(d, fn)
                files.append({"name": fn, "size": os.path.getsize(p),
                              "mtime": int(os.path.getmtime(p))})
    except FileNotFoundError:
        pass
    files.sort(key=lambda x: x["name"])
    try:
        d0 = datetime.strptime(date, "%Y%m%d")
    except ValueError:
        abort(400)
    return render_template(
        "cam.html", cam=cam, date=date,
        prev=(d0 - timedelta(days=1)).strftime("%Y%m%d"),
        next=(d0 + timedelta(days=1)).strftime("%Y%m%d") if d0 < datetime.now() else None,
        segments=files)


@app.route("/media/<cam>/<fname>")
@login_required
def media(cam, fname):
    if cam not in cam_numbers() or not FNAME_RE.match(fname):
        abort(404)
    src = os.path.join(REC, f"cam-{cam}", fname)
    if not os.path.isfile(src):
        abort(404)
    os.makedirs(CACHE, exist_ok=True)
    dst = os.path.join(CACHE, f"{cam}_{fname[:-4]}.mp4")
    # 每个分段一把锁：防止浏览器/多客户端并发触发两个 ffmpeg 写同一个 .part
    key = f"{cam}_{fname}"
    with _MEDIA_LOCKS_GUARD:
        lock = _media_locks.setdefault(key, threading.Lock())
    with lock:
        if os.path.isfile(dst):
            return send_file(dst, mimetype="video/mp4", conditional=True)
        tmp = dst + ".part"
        errf = tmp + ".err"
        cmd = [
            "ffmpeg", "-nostdin", "-y", "-v", "error",
            "-i", src, "-map", "0:v:0", "-map", "0:a:0?",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "64k",
            "-movflags", "frag_keyframe+empty_moov+default_base_moof",
            "-f", "mp4", tmp]
        rc = 1
        detail = ""
        try:
            try:
                with open(errf, "wb") as ef:
                    rc = subprocess.run(cmd, stdout=subprocess.DEVNULL,
                                        stderr=ef, timeout=300).returncode
            except subprocess.TimeoutExpired:
                rc = 124
            if rc != 0:
                try:
                    with open(errf, "rb") as ef:
                        detail = ef.read()[-300:].decode("utf-8", "replace")
                except OSError:
                    pass
                abort(500, description=f"转封装失败 rc={rc} {detail}")
            if not os.path.isfile(tmp) or os.path.getsize(tmp) == 0:
                abort(500, description="转封装输出为空")
            os.replace(tmp, dst)
            _trim_cache()
        finally:
            try:
                os.remove(errf)
            except OSError:
                pass
            # 失败路径下 tmp 仍存在则清掉（成功时已改名，不存在）
            try:
                os.remove(tmp)
            except OSError:
                pass
    return send_file(dst, mimetype="video/mp4", conditional=True)


@app.route("/raw/<cam>/<fname>")
@login_required
def raw(cam, fname):
    if cam not in cam_numbers() or not FNAME_RE.match(fname):
        abort(404)
    src = os.path.join(REC, f"cam-{cam}", fname)
    if not os.path.isfile(src):
        abort(404)
    return send_file(src, as_attachment=True, download_name=f"cam{cam}_{fname}")


def _trim_cache():
    entries = []
    total = 0
    for fn in os.listdir(CACHE):
        p = os.path.join(CACHE, fn)
        if os.path.isfile(p):
            st = os.stat(p)
            entries.append((st.st_mtime, p, st.st_size))
            total += st.st_size
    entries.sort()
    for mtime, p, size in entries:
        if total <= CACHE_LIMIT:
            break
        try:
            os.remove(p)
            total -= size
        except OSError:
            pass


@app.route("/api/password", methods=["POST"])
@login_required
def api_password():
    d = request.get_json(force=True) or {}
    s = load_settings()
    if not check_password(d.get("old", ""), s["password_hash"]):
        return jsonify({"ok": False, "error": "原密码错误"}), 400
    new = d.get("new", "")
    if len(new) < 6:
        return jsonify({"ok": False, "error": "新密码至少 6 位"}), 400
    s["password_hash"] = _hash(new)
    save_settings(s)
    return jsonify({"ok": True, "message": "密码已更新"})


# ===== 配置管理（摄像头与流地址） =====
def _systemctl(*args):
    """执行 systemctl；NVR_DRYRUN=1 时仅模拟，便于本机验证"""
    if os.environ.get("NVR_DRYRUN") == "1":
        return 0, "dryrun"
    try:
        r = subprocess.run(["systemctl", *args], capture_output=True,
                           text=True, timeout=60)
        return r.returncode, (r.stdout + r.stderr).strip()[-200:]
    except Exception as e:
        return -1, str(e)[:200]


def _apply_camera_changes(old_rows, new_rows):
    """按配置差异启停/重启录制单元，返回逐路处置结果"""
    old = {r["num"]: r for r in old_rows if r["enabled"]}
    new = {r["num"]: r for r in new_rows if r["enabled"]}
    actions = []
    def do(num, verb, *flags):
        rc, msg = _systemctl(verb, *flags, f"nvr-rec@{num}")
        actions.append({"num": num, "action": verb + (" " + " ".join(flags) if flags else ""),
                        "ok": rc == 0, "detail": msg})
    for num in old.keys() - new.keys():
        do(num, "disable", "--now")
    for num in new.keys() - old.keys():
        do(num, "enable", "--now")
    for num in new.keys() & old.keys():
        keys = ("pw", "sub", "main")
        if any(old[num].get(k, "") != new[num].get(k, "") for k in keys):
            do(num, "restart")
        elif new[num]["enabled"] != old[num]["enabled"]:
            do(num, "enable", "--now")
    return actions


@app.route("/settings")
@login_required
def settings():
    rows = parse_cameras()
    states = _rec_states([r["num"] for r in rows])
    for r in rows:
        r["rec"] = states.get(r["num"], "unknown") if r["enabled"] else "disabled"
        r["urls"] = cam_stream_urls(r)
    return render_template("settings.html", cams=rows,
                           default_sub=DEFAULT_SUB_URL, default_main=DEFAULT_MAIN_URL)


@app.route("/api/cameras")
@login_required
def api_cameras():
    return jsonify({"ok": True, "cameras": parse_cameras(),
                    "defaults": {"sub": DEFAULT_SUB_URL, "main": DEFAULT_MAIN_URL}})


@app.route("/api/cameras", methods=["POST"])
@login_required
def api_cameras_save():
    data = request.get_json(force=True, silent=True) or {}
    rows = data.get("cameras")
    if not isinstance(rows, list):
        return jsonify({"ok": False, "error": "cameras 必须是数组"}), 400
    cleaned = []
    seen = set()
    for i, r in enumerate(rows):
        if not isinstance(r, dict):
            return jsonify({"ok": False, "error": f"第 {i+1} 行格式错误"}), 400
        num = str(r.get("num", "")).strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,24}", num):
            return jsonify({"ok": False, "error": f"第 {i+1} 行标识非法：{num!r}"}), 400
        if num in seen:
            return jsonify({"ok": False, "error": f"标识重复：{num}"}), 400
        seen.add(num)
        item = {
            "num": num,
            "pw": str(r.get("pw", "") or "").strip(),
            "sub": str(r.get("sub", "") or "").strip(),
            "main": str(r.get("main", "") or "").strip(),
            "note": str(r.get("note", "") or "").strip(),
            "enabled": bool(r.get("enabled", True)),
        }
        for k in ("pw", "sub", "main"):
            if any(ch.isspace() for ch in item[k]):
                return jsonify({"ok": False, "error": f"{num} 的 {k} 不能含空格"}), 400
        cleaned.append(item)
    old = parse_cameras()
    write_cameras(cleaned)
    actions = _apply_camera_changes(old, cleaned)
    return jsonify({"ok": True, "saved": len(cleaned), "actions": actions})


if __name__ == "__main__":
    pwd = init_settings()
    if pwd:
        print(f"[init] 初始密码 admin / {pwd}", flush=True)
    app.run(host="0.0.0.0", port=8081, threaded=True)
