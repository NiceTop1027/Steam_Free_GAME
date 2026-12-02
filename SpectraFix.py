#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SpectraFix — Spectratick Unlocker 출력 보정 도구

Spectratick Unlocker 가 만든 lua/acf 를 실제로 동작하는 형태로 고칩니다.

  python SpectraFix.py            전체 lua 일괄 보정 + 깨진 acf 복구
  python SpectraFix.py 730        특정 AppID 추가/보정
  python SpectraFix.py --check    점검만 (파일 수정 안 함)
  python SpectraFix.py --restart  작업 후 스팀 재시작

고치는 것:
  1) 0으로 채워진 가짜 복호화 키 제거  (OST 가 진짜 키를 덮어쓰던 원인)
  2) setManifestid 누락분을 실제 GID/용량으로 채움
  3) lua 를 config\\lua 와 config\\stplug-in 양쪽에 배치
  4) 파일 없이 "설치 완료"로 기록된 acf 를 재설치 상태로 되돌림
  5) 셰이더 depot(AppID) 키 확보, 키 없는 DLC depot 보강
  6) appinfo depot 에 config.oslist=windows 주입
  7) 허브/키 DB 에 없는 앱은 Walftech 에서 lua+manifest 를 받아 보강
  8) 접근 토큰이 필요한 앱은 경고로 알려줌
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import winreg
import zipfile

API = "https://api.steamcmd.net/v1/info/{}"
UA = {"User-Agent": "SpectraFix/1.0"}
ZERO_KEY = "0" * 64
DUMMY_KEY = "1" * 64

OK, WARN, BAD = "[OK]  ", "[WARN]", "[FAIL]"


# ────────────────────────────────────────────── 스팀 경로
def steam_path():
    for hive, key in (
        (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
    ):
        try:
            with winreg.OpenKey(hive, key) as k:
                p = winreg.QueryValueEx(k, "SteamPath")[0]
                if p and os.path.isdir(p):
                    return os.path.normpath(p)
        except OSError:
            pass
    for p in (r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"):
        if os.path.isdir(p):
            return p
    return None


# ────────────────────────────────────────────── 네트워크
def http_text(url, timeout=20):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def http_json(url, timeout=20):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def appinfo(appid):
    """api.steamcmd.net 에서 appinfo 조회. 실패하면 None."""
    try:
        d = http_json(API.format(appid))
    except Exception as e:
        print(f"       appinfo 조회 실패: {e}")
        return None
    node = (d.get("data") or {}).get(str(appid))
    if not node:
        return None
    return node


# ────────────────────────────────────────────── lua 파싱
RE_ADD = re.compile(r"addappid\(\s*(\d+)\s*(?:,\s*[01]\s*(?:,\s*\"([0-9a-fA-F]{64})\")?\s*)?\)")
RE_MAN = re.compile(r"setManifestid\(\s*(\d+)\s*,\s*\"(\d+)\"\s*(?:,\s*(\d+)\s*)?\)")


RE_TOKEN = re.compile(r"addtoken\(\s*(\d+)\s*,\s*\"([0-9A-Za-z]+)\"\s*\)")


def parse_lua(text):
    """lua 텍스트 -> (appid, {depot: {'gid','size','key','token'}})"""
    appid = None
    depots = {}
    for m in RE_ADD.finditer(text):
        did = int(m.group(1))
        key = m.group(2)
        depots.setdefault(did, {})
        if key:
            depots[did]["key"] = key
        if appid is None:
            appid = did
    for m in RE_MAN.finditer(text):
        did = int(m.group(1))
        depots.setdefault(did, {})
        depots[did]["gid"] = m.group(2)
        if m.group(3):
            depots[did]["size"] = int(m.group(3))
    for m in RE_TOKEN.finditer(text):
        did = int(m.group(1))
        depots.setdefault(did, {})["token"] = m.group(2)
    return appid, depots


# ────────────────────────────────────────────── lua 생성
def build_lua(appid, depots, title="", shader="", token=""):
    lines = []
    if title:
        lines.append(f"-- {title} ({appid}) — SpectraFix")
    if shader:
        lines.append(f'addappid({appid},0,"{shader}")')
    else:
        lines.append(f"addappid({appid})")
    if token:
        lines.append(f'addtoken({appid},"{token}")')
    for did in sorted(depots):
        info = depots[did]
        if did == appid:
            continue
        key = info.get("key")
        gid = info.get("gid")
        size = info.get("size")
        if key and key != ZERO_KEY:
            lines.append(f'addappid({did},0,"{key}")')
        else:
            lines.append(f"addappid({did})")
        if gid:
            if size:
                lines.append(f'setManifestid({did},"{gid}",{size})')
            else:
                lines.append(f'setManifestid({did},"{gid}")')
    return "\n".join(lines) + "\n"


HUB = "https://maniluahub.com/api/files/{}/lua"
KEY_DB = "https://cdn.jsdelivr.net/gh/steamtools-games/ManifestHub3@main/archive/depotkeys.json"
KEY_CACHE = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or ".", "SpectraFix", "depotkeys.json"
)
TOKEN_DB = "https://cdn.jsdelivr.net/gh/steamtools-games/ManifestHub3@main/archive/appaccesstokens.json"
TOKEN_CACHE = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or ".", "SpectraFix", "tokens.json"
)
KEY_TTL = 7 * 86400
_KEY_DB = None
_TOKEN_DB = None


def depot_key_db():
    """커뮤니티 depot 키 DB. 7일 캐시, 실패 시 캐시 재사용."""
    global _KEY_DB
    if _KEY_DB is not None:
        return _KEY_DB
    try:
        if os.path.isfile(KEY_CACHE) and time.time() - os.path.getmtime(KEY_CACHE) < KEY_TTL:
            _KEY_DB = json.load(open(KEY_CACHE, encoding="utf-8"))
            return _KEY_DB
    except Exception:
        pass
    try:
        txt = http_text(KEY_DB, timeout=120)
        _KEY_DB = json.loads(txt)
        os.makedirs(os.path.dirname(KEY_CACHE), exist_ok=True)
        open(KEY_CACHE, "w", encoding="utf-8").write(txt)
    except Exception as e:
        print(f"{WARN} depot 키 DB 갱신 실패: {e}")
        try:
            _KEY_DB = json.load(open(KEY_CACHE, encoding="utf-8"))
        except Exception:
            _KEY_DB = {}
    return _KEY_DB


def access_token_db():
    """접근 토큰 DB. 7일 캐시, 실패 시 캐시 재사용."""
    global _TOKEN_DB
    if _TOKEN_DB is not None:
        return _TOKEN_DB
    try:
        if os.path.isfile(TOKEN_CACHE) and time.time() - os.path.getmtime(TOKEN_CACHE) < KEY_TTL:
            _TOKEN_DB = json.load(open(TOKEN_CACHE, encoding="utf-8"))
            return _TOKEN_DB
    except Exception:
        pass
    try:
        txt = http_text(TOKEN_DB, timeout=60)
        _TOKEN_DB = json.loads(txt)
        os.makedirs(os.path.dirname(TOKEN_CACHE), exist_ok=True)
        open(TOKEN_CACHE, "w", encoding="utf-8").write(txt)
    except Exception:
        try:
            _TOKEN_DB = json.load(open(TOKEN_CACHE, encoding="utf-8"))
        except Exception:
            _TOKEN_DB = {}
    return _TOKEN_DB


def hub_keys(appid):
    """maniluahub lua 에서 depot 별 복호화 키를 가져온다."""
    try:
        txt = http_text(HUB.format(appid))
    except Exception:
        return {}
    out = {}
    for m in re.finditer(
        r'addappid\(\s*(\d+)\s*,\s*\d+\s*,\s*"([0-9a-fA-F]{64})"', txt
    ):
        k = m.group(2).lower()
        if k != ZERO_KEY:
            out[m.group(1)] = k
    return out


def shader_key(appid, keep_keys, hub):
    """셰이더 depot(= AppID) 복호화 키."""
    k = keep_keys.get(appid) or hub.get(str(appid)) or depot_key_db().get(str(appid)) or ""
    return "" if k == ZERO_KEY else k.strip().lower()


def real_depots(appid, node, keep_keys, hub=None):
    """appinfo 에서 실제로 받아야 할 depot 목록 구성."""
    out = {}
    hub = hub_keys(appid) if hub is None else hub
    db = depot_key_db()
    dep = node.get("depots") or {}
    for did, dv in dep.items():
        if not did.isdigit():
            continue
        did = int(did)
        pub = ((dv.get("manifests") or {}).get("public")) or {}
        gid = pub.get("gid")
        if not gid:
            continue
        cfg = dv.get("config") or {}
        # 설치 스크립트 전용 depot 은 제외
        if cfg.get("installscript") == "1":
            continue
        # 공용 설치 depot 은 제외 (Steamworks 재배포판 등)
        if dv.get("sharedinstall") == "1":
            continue
        # OS 필터: windows 가 아닌 depot 은 받지 않음
        oslist = cfg.get("oslist")
        if oslist and "windows" not in oslist:
            continue
        # 리전 필터: steamglobal 이 아닌 depot 은 받지 않음
        realm = cfg.get("realm")
        if realm and realm != "steamglobal":
            continue
        out[did] = {"gid": str(gid), "size": int(pub.get("size") or 0)}
        k = keep_keys.get(did) or hub.get(str(did)) or db.get(str(did))
        if k and k != ZERO_KEY:
            out[did]["key"] = k.strip().lower()

    return out


# ────────────────────────────────────────────── acf 복구
def repair_acf(steam, appid, apply_fix, depots=None):
    acf = os.path.join(steam, "steamapps", f"appmanifest_{appid}.acf")
    if not os.path.isfile(acf):
        return "acf 없음 (미설치 — 스팀에서 설치하면 됨)"

    txt = open(acf, encoding="utf-8", errors="replace").read()
    m_sf = re.search(r'"StateFlags"\s+"(\d+)"', txt)
    m_id = re.search(r'"installdir"\s+"([^"]*)"', txt)
    if not m_sf or not m_id:
        return "acf 형식 이상"

    sf = int(m_sf.group(1))
    folder = os.path.join(steam, "steamapps", "common", m_id.group(1))
    nfiles = 0
    if os.path.isdir(folder):
        for _root, _dirs, files in os.walk(folder):
            nfiles += len(files)
            if nfiles > 3:
                break

    # StateFlags 4 = 설치 완료. 그런데 파일이 없으면 가짜 설치 상태.
    if sf & 4 and nfiles <= 1:
        if not apply_fix:
            return f"가짜 설치 상태 (StateFlags {sf}, 파일 {nfiles}개)"
        txt = re.sub(r'("StateFlags"\s+")4(")', r"\g<1>2\g<2>", txt, count=1)
        txt = re.sub(r'("SizeOnDisk"\s+")[^"]*(")', r"\g<1>0\g<2>", txt, count=1)
        if depots:
            blocks = "".join(
                '\t\t"%s"\n\t\t{\n\t\t\t"manifest"\t\t"%s"\n\t\t\t"size"\t\t"%s"\n\t\t}\n'
                % (d, i["gid"], i["size"])
                for d, i in depots.items()
            )
            txt = re.sub(
                r'("InstalledDepots"\s*\{).*?(\n\t\})',
                lambda m: m.group(1) + "\n" + blocks + "\t}",
                txt,
                count=1,
                flags=re.S,
            )
        open(acf, "w", encoding="utf-8", newline="\n").write(txt)
        return "가짜 설치 상태 → 재설치 상태로 복구 (depot 목록 정리)"
    return f"정상 (StateFlags {sf}, 파일 {nfiles}개)"


# ────────────────────────────────────────────── appinfo depot config 보정
def _bv_parse(buf, pos):
    nodes = []
    while True:
        t = buf[pos]
        pos += 1
        if t == 0x08:
            return nodes, pos
        key = int.from_bytes(buf[pos:pos + 4], "little")
        pos += 4
        if t == 0x00:
            kids, pos = _bv_parse(buf, pos)
            nodes.append({"t": t, "k": key, "kids": kids})
        elif t == 0x01:
            e = buf.index(0, pos)
            nodes.append({"t": t, "k": key, "v": bytes(buf[pos:e])})
            pos = e + 1
        elif t in (0x02, 0x03, 0x04, 0x06):
            nodes.append({"t": t, "k": key, "v": bytes(buf[pos:pos + 4])})
            pos += 4
        elif t in (0x07, 0x0A):
            nodes.append({"t": t, "k": key, "v": bytes(buf[pos:pos + 8])})
            pos += 8
        elif t == 0x05:
            while pos + 1 < len(buf) and not (buf[pos] == 0 and buf[pos + 1] == 0):
                pos += 2
            pos += 2
            nodes.append({"t": t, "k": key, "v": b""})
        else:
            raise ValueError(f"binary vdf type {t:#x}")
    return nodes, pos


def _bv_ser(nodes, out):
    for n in nodes:
        out.append(n["t"])
        out += n["k"].to_bytes(4, "little")
        if n["t"] == 0x00:
            _bv_ser(n["kids"], out)
        elif n["t"] == 0x01:
            out += n["v"] + b"\0"
        elif n["t"] in (0x02, 0x03, 0x04, 0x06, 0x07, 0x0A):
            out += n["v"]
        elif n["t"] == 0x05:
            out += n["v"] + b"\0\0"
    out.append(0x08)


def ensure_appinfo_depot_config(steam, appid, depots):
    """appinfo.vdf 의 depot 에 config.oslist=windows 를 넣는다.

    Valve appinfo 에 config(oslist) 가 없는 앱은 Steam 이 depot 의존성
    생성을 0개로 돌려 'Invalid content configuration' 으로 실패한다.
    """
    p = os.path.join(steam, "appcache", "appinfo.vdf")
    if not os.path.isfile(p) or not depots:
        return ""
    try:
        b = bytearray(open(p, "rb").read())
        so = int.from_bytes(b[8:16], "little", signed=True)
        n = int.from_bytes(b[so:so + 4], "little")
        sp = so + 4
        strs = []
        for _ in range(n):
            e = b.index(0, sp)
            strs.append(bytes(b[sp:e]))
            sp = e + 1
        idx_config = strs.index(b"config")
        idx_oslist = strs.index(b"oslist")
        idx_windows = strs.index(b"windows")
        want = {}
        for d in depots:
            try:
                want[strs.index(str(d).encode())] = d
            except ValueError:
                pass
        if not want:
            return ""
        pos = 16
        while True:
            a = int.from_bytes(b[pos:pos + 4], "little")
            if a == appid:
                break
            if a == 0:
                return ""
            pos += 8 + int.from_bytes(b[pos + 4:pos + 8], "little")
        size = int.from_bytes(b[pos + 4:pos + 8], "little")
        d0 = pos + 8 + 40 + 20
        d1 = pos + 8 + size
        body = bytes(b[d0:d1])
        root, used = _bv_parse(body, 0)
        if used != len(body):
            return ""
        deps = [x for x in root[0]["kids"] if x["k"] == 362]
        if not deps:
            return ""
        added = 0
        for dep in deps[0]["kids"]:
            if dep["k"] not in want or dep["t"] != 0:
                continue
            if any(c["k"] == idx_config for c in dep["kids"]):
                continue
            dep["kids"].append({
                "t": 0x00, "k": idx_config,
                "kids": [{"t": 0x01, "k": idx_oslist, "v": strs[idx_windows]}],
            })
            added += 1
        if not added:
            return ""
        nb = bytearray()
        _bv_ser(root, nb)
        nb = bytes(nb)
        delta = len(nb) - len(body)
        import hashlib
        out = bytearray()
        out += b[:pos + 4]
        out += (size + delta).to_bytes(4, "little")
        out += b[pos + 8:d0 - 20]
        out += hashlib.sha1(nb).digest()
        out += nb
        out += b[d1:]
        out[8:16] = (so + delta).to_bytes(8, "little", signed=True)
        bak = p + ".spectrafix.bak"
        if not os.path.isfile(bak):
            shutil.copy2(p, bak)
        open(p, "wb").write(out)
        return f"depot {added}개 config 추가 (스팀 재시작 필요)"
    except Exception as e:
        return f"건너뜀 ({e})"


# ────────────────────────────────────────────── Walftech 대체 소스
WALFTECH = "https://walftech.com/generator.html"


def walftech_fetch(steam, appid, node):
    """Walftech 에서 lua+manifest 를 받아 depot 키/GID/manifest 를 보강한다.

    ManifestHub/키 DB 에 없는 앱(주로 성인/비주류)의 마지막 대체 소스.
    Cloudflare 게이트 때문에 headless 로는 막혀서 실제 Edge/Chrome 창을 띄운다.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("       └ playwright 설치 중...")
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "--quiet", "playwright"],
            capture_output=True,
        )
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            print(f"{WARN}       └ playwright 없음 — Walftech 건너뜀")
            return None, "", "", 0

    tmp = tempfile.mkdtemp(prefix="spectrafix-")
    zpath = os.path.join(tmp, f"{appid}.zip")
    last_msg = ""
    for attempt in (1, 2):
        try:
            with sync_playwright() as p:
                browser = None
                for channel in ("msedge", "chrome"):
                    try:
                        browser = p.chromium.launch(
                            channel=channel, headless=False, args=["--window-position=-2000,-2000"]
                        )
                        break
                    except Exception:
                        continue
                if browser is None:
                    raise RuntimeError("Edge/Chrome 실행 실패")
                try:
                    ctx = browser.new_context(accept_downloads=True)
                    page = ctx.new_page()
                    page.on("dialog", lambda dlg: dlg.accept())
                    page.goto(WALFTECH, wait_until="domcontentloaded", timeout=90000)
                    page.wait_for_timeout(3000)
                    page.fill("#appid-input", str(appid))
                    page.wait_for_timeout(900)
                    with page.expect_download(timeout=60000) as dl:
                        page.evaluate("document.getElementById('submit-button').click()")
                    dl.value.save_as(zpath)
                finally:
                    browser.close()
            if os.path.isfile(zpath) and os.path.getsize(zpath) > 500:
                break
        except Exception as e:
            last_msg = str(e).splitlines()[0] if str(e) else e.__class__.__name__
            time.sleep(3)
    if not os.path.isfile(zpath) or os.path.getsize(zpath) <= 500:
        print(f"       └ Walftech 실패 ({last_msg[:70]})")
        shutil.rmtree(tmp, ignore_errors=True)
        return None, "", "", 0

    sizes = {}
    for did, dv in (node.get("depots") or {}).items():
        if did.isdigit():
            pub = ((dv.get("manifests") or {}).get("public")) or {}
            if pub.get("size"):
                sizes[int(did)] = int(pub["size"])

    depots = {}
    shader = ""
    token = ""
    manifests = 0
    try:
        with zipfile.ZipFile(zpath) as z:
            for name in z.namelist():
                low = name.lower()
                data = z.read(name)
                if low.endswith(".lua"):
                    _a, dps = parse_lua(data.decode("utf-8", "replace"))
                    for did, info in dps.items():
                        if did == appid:
                            if info.get("key"):
                                shader = info["key"]
                            if info.get("token"):
                                token = info["token"]
                            continue
                        if info.get("gid"):
                            depots[did] = {
                                "gid": info["gid"],
                                "size": info.get("size") or sizes.get(did, 0),
                                "key": info.get("key", ""),
                            }
                elif low.endswith(".manifest"):
                    base = os.path.basename(name)
                    if re.fullmatch(r"\d+_\d+\.manifest", base):
                        os.makedirs(os.path.join(steam, "depotcache"), exist_ok=True)
                        open(os.path.join(steam, "depotcache", base), "wb").write(data)
                        manifests += 1
    except Exception as e:
        print(f"       └ Walftech 압축 해제 실패 ({e})")
        return None, "", "", 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    if not depots:
        print("       └ Walftech 에도 depot 정보 없음")
        return None, "", "", 0
    return depots, shader, token, manifests


# ────────────────────────────────────────────── lua 보정
def fix_lua(steam, path, apply_fix):
    name = os.path.basename(path)
    try:
        text = open(path, encoding="utf-8", errors="replace").read()
    except OSError as e:
        print(f"{BAD} {name}: 읽기 실패 {e}")
        return None

    appid, depots = parse_lua(text)
    if not appid:
        print(f"{WARN} {name}: AppID 를 못 찾음 — 건너뜀")
        return None

    node = appinfo(appid)
    if node is None:
        print(f"{WARN} {appid}: appinfo 없음 — lua 유지")
        return appid

    title = ((node.get("common") or {}).get("name")) or ""
    token = depots.get(appid, {}).get("token") or access_token_db().get(str(appid)) or ""
    need_token = bool(node.get("_missing_token")) or bool(token)

    keep_keys = {d: i["key"] for d, i in depots.items() if i.get("key")}
    hub = hub_keys(appid)
    shader = shader_key(appid, keep_keys, hub)

    # 이미 키/GID 가 완비된 lua 는 그대로 유지 (불필요한 Walftech 재요청 방지)
    lua_good = bool(depots) and any(d == appid for d in depots) and all(
        d == appid or (i.get("key") and i.get("key") != ZERO_KEY and i.get("gid"))
        for d, i in depots.items()
    )
    if lua_good:
        fresh = {
            d: {"gid": i["gid"], "size": i.get("size", 0), "key": i.get("key", "")}
            for d, i in depots.items()
            if d != appid and i.get("gid")
        }
        need_alt = need_token and not token
    else:
        fresh = real_depots(appid, node, keep_keys, hub)
        need_alt = (
            (not fresh)
            or (not shader)
            or (need_token and not token)
            or any(not i.get("key") for i in fresh.values())
        )

    if need_alt:
        if apply_fix:
            alt, alt_shader, alt_token, nman = walftech_fetch(steam, appid, node)
            if alt:
                fresh = alt
                shader = shader or alt_shader
                token = token or alt_token
                print(f"       └ Walftech 대체 소스 적용 (manifest {nman}개)")
        else:
            print("       └ Walftech 대체 소스 필요")

    if not fresh:
        print(f"{BAD} {appid} {title}: 공개 depot 없음 — 이 AppID 는 이 방식으로 불가")
        return appid

    for info in fresh.values():
        if not info.get("key"):
            info["key"] = DUMMY_KEY

    zero_keys = [d for d, i in depots.items() if i.get("key") == ZERO_KEY]
    new_text = build_lua(appid, fresh, title, shader, token)

    if new_text == text:
        print(f"{OK} {appid} {title}: 이미 정상 ({len(fresh)} depot)")
    elif apply_fix:
        for p in lua_targets(steam, appid):
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "w", encoding="utf-8", newline="\n").write(new_text)
        note = f"{len(fresh)} depot 로 재작성"
        if zero_keys:
            note += f", 0키 {len(zero_keys)}개 제거"
        print(f"{OK} {appid} {title}: {note}")
    else:
        print(f"{WARN} {appid} {title}: 보정 필요 ({len(fresh)} depot)")

    if apply_fix:
        print(f"       └ {ensure_acf(steam, appid, node, fresh)}")
        if shader:
            print("       └ 셰이더 키 적용")
        elif not lua_good:
            print(f"{WARN}       └ 셰이더 키를 못 찾음 — 시작 시 Missing decryption key 가능")
        r = ensure_appinfo_depot_config(steam, appid, fresh)
        if r:
            print(f"       └ appinfo: {r}")

    if need_token:
        print(f"       └ 접근 토큰 필요 앱 — addtoken({appid},\"<토큰>\") 없으면 다운로드 실패")

    st = repair_acf(steam, appid, apply_fix, fresh)
    print(f"       └ acf: {st}")
    return appid


def lua_targets(steam, appid):
    return [
        os.path.join(steam, "config", "lua", f"{appid}.lua"),
        os.path.join(steam, "config", "stplug-in", f"{appid}.lua"),
    ]


# ────────────────────────────────────────────── acf 생성
ACF_TMPL = """\"AppState\"
{{
	\"appid\"		\"{appid}\"
	\"Universe\"		\"1\"
	\"name\"		\"{name}\"
	\"StateFlags\"		\"4\"
	\"installdir\"		\"{installdir}\"
	\"LastUpdated\"		\"{now}\"
	\"LastPlayed\"		\"0\"
	\"SizeOnDisk\"		\"{size}\"
	\"StagingSize\"		\"0\"
	\"buildid\"		\"{buildid}\"
	\"LastOwner\"		\"0\"
	\"UpdateResult\"		\"0\"
	\"BytesToDownload\"		\"0\"
	\"BytesDownloaded\"		\"0\"
	\"BytesToStage\"		\"0\"
	\"BytesStaged\"		\"0\"
	\"TargetBuildID\"		\"{buildid}\"
	\"AutoUpdateBehavior\"		\"0\"
	\"AllowOtherDownloadsWhileRunning\"		\"0\"
	\"ScheduledAutoUpdate\"		\"0\"
	\"InstalledDepots\"
	{{
{depots}	}}
	\"UserConfig\"
	{{
		\"language\"		\"english\"
	}}
	\"MountedConfig\"
	{{
	}}
}}
"""


def ensure_acf(steam, appid, node, depots):
    """acf 가 없으면 만든다.

    Steam 은 acf 가 있어야 앱을 라이브러리에 넣고 appinfo 를 받아온다.
    InstalledDepots 를 채워두면 '설치됨'으로 인식되어 검증만 하면 다운로드된다.
    """
    acf = os.path.join(steam, "steamapps", f"appmanifest_{appid}.acf")
    if os.path.isfile(acf):
        return "acf 있음"

    common = node.get("common") or {}
    cfg = node.get("config") or {}
    branches = ((node.get("depots") or {}).get("branches") or {}).get("public") or {}
    name = (common.get("name") or "").replace('"', "'")
    installdir = cfg.get("installdir") or name
    buildid = str(branches.get("buildid") or 0)

    blocks = []
    total = 0
    for did, d in depots.items():
        blocks.append(
            '\t\t"%s"\n\t\t{\n\t\t\t"manifest"\t\t"%s"\n'
            '\t\t\t"size"\t\t"%s"\n\t\t}\n' % (did, d["gid"], d["size"])
        )
        total += d["size"]

    os.makedirs(os.path.join(steam, "steamapps"), exist_ok=True)
    with open(acf, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(
            ACF_TMPL.format(
                appid=appid,
                name=name,
                installdir=installdir,
                buildid=buildid,
                size=total,
                now=int(time.time()),
                depots="".join(blocks),
            )
        )
    return "acf \uc0dd\uc131 (depot %d\uac1c, %.2fGB)" % (len(depots), total / 1e9)


# ────────────────────────────────────────────── 스팀 재시작
def restart_steam(steam):
    exe = os.path.join(steam, "steam.exe")
    print("\n스팀 재시작...")
    subprocess.run(
        ["taskkill", "/F", "/IM", "steam.exe", "/T"],
        capture_output=True,
    )
    time.sleep(6)
    subprocess.Popen([exe])
    print("       재시작 요청 완료 (로그인까지 30초 정도)")


# ────────────────────────────────────────────── 앱 추가
def add_app(steam, a, apply_fix=True):
    """새 AppID 를 라이브러리에 추가한다. 성공 여부 반환."""
    node = appinfo(a)
    if not node:
        print(f"{BAD} {a}: appinfo 없음")
        return False
    title = ((node.get("common") or {}).get("name")) or ""
    hub = hub_keys(a)
    shader = shader_key(a, {}, hub)
    token = access_token_db().get(str(a)) or ""
    fresh = real_depots(a, node, {}, hub)
    need_alt = (
        (not fresh)
        or (not shader)
        or (bool(node.get("_missing_token")) and not token)
        or any(not i.get("key") for i in fresh.values())
    )
    if need_alt and apply_fix:
        alt, alt_shader, alt_token, nman = walftech_fetch(steam, a, node)
        if alt:
            fresh = alt
            shader = shader or alt_shader
            token = token or alt_token
            print(f"       └ Walftech 대체 소스 적용 (manifest {nman}개)")
    if not fresh:
        print(f"{BAD} {a} {title}: 공개 depot 없음")
        return False
    for info in fresh.values():
        if not info.get("key"):
            info["key"] = DUMMY_KEY
    if not apply_fix:
        print(f"{WARN} {a} {title}: 추가 필요 ({len(fresh)} depot)")
        return True

    txt = build_lua(a, fresh, title, shader, token)
    for t in lua_targets(steam, a):
        os.makedirs(os.path.dirname(t), exist_ok=True)
        open(t, "w", encoding="utf-8", newline="\n").write(txt)
    st = ensure_acf(steam, a, node, fresh)
    print(f"{OK} {a} {title}: 새로 추가 ({len(fresh)} depot)")
    print(f"       └ {st}")
    r = ensure_appinfo_depot_config(steam, a, fresh)
    if r:
        print(f"       └ appinfo: {r}")
    if token:
        print("       └ 접근 토큰 적용")
    return True


def iter_lua_apps(steam):
    """lua 폴더에 있는 AppID 목록 (중복 제거)."""
    seen = set()
    for sub in ("lua", "stplug-in"):
        d = os.path.join(steam, "config", sub)
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d)):
            if not f.endswith(".lua"):
                continue
            a, _ = parse_lua(
                open(os.path.join(d, f), encoding="utf-8", errors="replace").read()
            )
            if a and a not in seen:
                seen.add(a)
    return sorted(seen)


# ────────────────────────────────────────────── main
def main():
    args = [a for a in sys.argv[1:]]
    check_only = "--check" in args
    do_restart = "--restart" in args
    ids = [int(a) for a in args if a.isdigit()]

    steam = steam_path()
    if not steam:
        print(f"{BAD} 스팀 설치 경로를 찾지 못했습니다.")
        return 1
    print(f"스팀 경로: {steam}")
    print(f"모드: {'점검' if check_only else '수정'}\n")

    # OST 설정 확인
    toml = os.path.join(steam, "opensteamtool.toml")
    if not os.path.isfile(toml):
        print(f"{WARN} opensteamtool.toml 없음 — manifest 다운로드가 막힐 수 있습니다")

    targets = []
    if ids:
        targets = ids
    else:
        targets = iter_lua_apps(steam)

    if not targets:
        print("보정할 lua 가 없습니다. Spectratick Unlocker 로 게임을 먼저 추가하세요.")
        return 0

    print(f"대상 {len(targets)}개\n" + "-" * 60)
    done = []
    for a in targets:
        p = os.path.join(steam, "config", "lua", f"{a}.lua")
        if not os.path.isfile(p):
            p = os.path.join(steam, "config", "stplug-in", f"{a}.lua")
        if os.path.isfile(p):
            fix_lua(steam, p, not check_only)
            done.append(a)
        else:
            if add_app(steam, a, not check_only):
                done.append(a)

    print("-" * 60)
    print(f"처리 {len(done)}개")
    if not check_only:
        print("\n이제 스팀에서 해당 게임 → 설치 를 누르면 실제로 다운로드됩니다.")
    if do_restart and not check_only:
        restart_steam(steam)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n중단")
        sys.exit(130)
