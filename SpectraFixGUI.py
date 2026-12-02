#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SpectraFix — 데스크톱 GUI (Windows)"""
import ctypes
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import SpectraFix as core

APP_TITLE = "SpectraFix"
BG = "#0b0d12"
PANEL = "#12161f"
PANEL2 = "#171c28"
FG = "#e6edf3"
MUTED = "#8b98a9"
ACCENT = "#00d4ff"
OKC = "#3ddc84"
WARNC = "#ffb020"
BADC = "#ff5d5d"


def res(name):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


def appinfo_quiet(appid):
    try:
        req = urllib.request.Request(
            core.API.format(appid), headers={"User-Agent": "SpectraFixGUI/1.0"}
        )
        with urllib.request.urlopen(req, timeout=12) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        return (d.get("data") or {}).get(str(appid))
    except Exception:
        return None


def find_lua(steam, appid):
    for sub in ("lua", "stplug-in"):
        p = os.path.join(steam, "config", sub, f"{appid}.lua")
        if os.path.isfile(p):
            return p
    return None


def acf_info(steam, appid):
    p = os.path.join(steam, "steamapps", f"appmanifest_{appid}.acf")
    if not os.path.isfile(p):
        return None
    try:
        t = open(p, encoding="utf-8", errors="replace").read()
    except OSError:
        return None
    sf = re.search(r'"StateFlags"\s+"(\d+)"', t)
    idir = re.search(r'"installdir"\s+"([^"]*)"', t)
    if not sf or not idir:
        return None
    folder = os.path.join(steam, "steamapps", "common", idir.group(1))
    n = 0
    if os.path.isdir(folder):
        for _r, _d, fs in os.walk(folder):
            n += len(fs)
            if n > 3:
                break
    return int(sf.group(1)), n, folder


class QueueWriter:
    def __init__(self, q):
        self.q = q

    def write(self, s):
        if s:
            self.q.put(("out", s))

    def flush(self):
        pass


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
        self.title(f"{APP_TITLE} — Steam 설치 보정")
        self.geometry("1080x720")
        self.minsize(880, 560)
        self.configure(bg=BG)
        try:
            self.iconbitmap(res("icon.ico"))
        except Exception:
            pass

        self.steam = core.steam_path()
        self.q = queue.Queue()
        self.sq = queue.Queue()
        self.rows = {}
        self.busy = False
        self.titles = {}
        self.only_bad = tk.BooleanVar(value=False)

        self._style()
        self.deiconify()
        self.lift()
        self.after(400, self._bring_front)
        if not self.steam:
            self._build_error()
        else:
            self._build()
            self.refresh()
        self.after(80, self._poll)
        self.after(150, self._poll_search)

    # ── theme ─────────────────────────────────────────
    def _style(self):
        s = ttk.Style(self)
        try:
            s.theme_use("clam")
        except Exception:
            pass
        s.configure(".", background=BG, foreground=FG, fieldbackground=PANEL,
                    font=("Malgun Gothic", 9))
        s.configure("TFrame", background=BG)
        s.configure("Panel.TFrame", background=PANEL)
        s.configure("TLabel", background=BG, foreground=FG)
        s.configure("Muted.TLabel", background=BG, foreground=MUTED)
        s.configure("Title.TLabel", background=BG, foreground=FG,
                    font=("Malgun Gothic", 20, "bold"))
        s.configure("Sub.TLabel", background=BG, foreground=ACCENT,
                    font=("Malgun Gothic", 9))
        s.configure("TButton", background=PANEL2, foreground=FG, borderwidth=0,
                    focusthickness=0, padding=(12, 7), font=("Malgun Gothic", 9))
        s.map("TButton",
              background=[("active", "#232b3b"), ("disabled", "#161a22")],
              foreground=[("disabled", MUTED)])
        s.configure("Accent.TButton", background=ACCENT, foreground="#04121a",
                    font=("Malgun Gothic", 9, "bold"))
        s.map("Accent.TButton", background=[("active", "#4ee3ff"), ("disabled", "#2a4a55")])
        s.configure("Danger.TButton", background="#3a1c22", foreground="#ffb3b3")
        s.map("Danger.TButton", background=[("active", "#52262e")])
        s.configure("TEntry", fieldbackground=PANEL2, foreground=FG,
                    insertcolor=FG, bordercolor="#2a3242", padding=6)
        s.configure("Treeview", background=PANEL, fieldbackground=PANEL,
                    foreground=FG, rowheight=26, borderwidth=0,
                    font=("Malgun Gothic", 9))
        s.configure("Treeview.Heading", background=PANEL2, foreground=MUTED,
                    font=("Malgun Gothic", 9, "bold"), borderwidth=0)
        s.map("Treeview", background=[("selected", "#1d3b4a")],
              foreground=[("selected", FG)])
        s.configure("TCheckbutton", background=BG, foreground=MUTED)
        s.configure("Horizontal.TProgressbar", background=ACCENT,
                    troughcolor=PANEL2, borderwidth=0)

    # ── UI ────────────────────────────────────────────
    def _build(self):
        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", padx=22, pady=(18, 8))
        left = tk.Frame(head, bg=BG)
        left.pack(side="left")
        ttk.Label(left, text=APP_TITLE, style="Title.TLabel").pack(anchor="w")
        ttk.Label(left, text="Steam 설치 보정 · lua / acf / manifest 자동 복구",
                  style="Sub.TLabel").pack(anchor="w")
        right = tk.Frame(head, bg=BG)
        right.pack(side="right", anchor="ne")
        self.badge = tk.Label(right, text="준비", bg=PANEL2, fg=MUTED,
                              font=("Malgun Gothic", 9), padx=12, pady=6)
        self.badge.pack(anchor="e")

        info = tk.Frame(self, bg=BG)
        info.pack(fill="x", padx=22)
        ttk.Label(info, text="Steam:", style="Muted.TLabel").pack(side="left")
        ttk.Label(info, text=self.steam, style="Muted.TLabel").pack(side="left", padx=(6, 16))
        tk.Label(info, text="게임을 추가한 뒤 [전체 보정] → Steam에서 설치", bg=BG,
                 fg=MUTED, font=("Malgun Gothic", 9)).pack(side="left")

        sbar = tk.Frame(self, bg=BG)
        sbar.pack(fill="x", padx=22, pady=(12, 4))
        tk.Label(sbar, text="게임 검색", bg=BG, fg=ACCENT,
                 font=("Malgun Gothic", 10, "bold")).pack(side="left", padx=(0, 8))
        self.search_var = tk.StringVar()
        self.search_entry = ttk.Entry(sbar, textvariable=self.search_var, width=38)
        self.search_entry.pack(side="left")
        self.search_entry.bind("<KeyRelease>", self.on_search_key)
        self.search_entry.bind("<Return>", lambda e: self.do_search())
        ttk.Button(sbar, text="검색", command=self.do_search).pack(side="left", padx=(6, 4))
        ttk.Button(sbar, text="선택 추가", style="Accent.TButton",
                   command=self.add_search_selected).pack(side="left", padx=4)
        tk.Label(sbar, text="Steam 상점 검색 결과에서 고르세요", bg=BG, fg=MUTED,
                 font=("Malgun Gothic", 9)).pack(side="left", padx=10)
        ttk.Button(sbar, text="Steam 재시작", style="Danger.TButton",
                   command=self.restart_steam).pack(side="right", padx=3)
        ttk.Button(sbar, text="Steam 열기", command=self.open_steam).pack(side="right", padx=3)

        bar = tk.Frame(self, bg=BG)
        bar.pack(fill="x", padx=22, pady=(0, 8))
        ttk.Button(bar, text="전체 보정", style="Accent.TButton",
                   command=self.fix_all).pack(side="left", padx=(0, 4))
        ttk.Button(bar, text="선택 보정", command=self.fix_selected).pack(side="left", padx=4)
        ttk.Button(bar, text="새로고침", command=self.refresh).pack(side="left", padx=4)
        self.only_bad_cb = ttk.Checkbutton(
            bar, text="문제만 보기", variable=self.only_bad,
            command=self.refresh, style="TCheckbutton")
        self.only_bad_cb.pack(side="left", padx=10)
        self.sel_lbl = ttk.Label(bar, text="", style="Muted.TLabel")
        self.sel_lbl.pack(side="right")

        self.res_frame = tk.Frame(self, bg=PANEL, highlightthickness=1,
                                  highlightbackground="#232b3b")
        self.res_tree = ttk.Treeview(self.res_frame, columns=("name", "appid"),
                                     show="headings", height=5, selectmode="browse")
        self.res_tree.heading("name", text="검색 결과")
        self.res_tree.heading("appid", text="AppID")
        self.res_tree.column("name", width=760, anchor="w")
        self.res_tree.column("appid", width=90, anchor="center", stretch=False)
        rvs = ttk.Scrollbar(self.res_frame, orient="vertical", command=self.res_tree.yview)
        self.res_tree.configure(yscrollcommand=rvs.set)
        self.res_tree.pack(side="left", fill="both", expand=True)
        rvs.pack(side="right", fill="y")
        self.res_tree.bind("<Double-1>", lambda e: self.add_search_selected())
        self.res_tree.tag_configure("mine", foreground=MUTED)
        self.res_frame.pack_forget()

        mid = tk.PanedWindow(self, orient="vertical", bg=BG, sashwidth=6,
                             borderwidth=0, sashrelief="flat")
        mid.pack(fill="both", expand=True, padx=22, pady=(0, 8))

        table = tk.Frame(mid, bg=PANEL, highlightthickness=1,
                         highlightbackground="#232b3b")
        cols = ("appid", "name", "status", "progress")
        self.tree = ttk.Treeview(table, columns=cols, show="headings",
                                 selectmode="extended")
        self.tree.heading("appid", text="AppID")
        self.tree.heading("name", text="게임")
        self.tree.heading("status", text="상태")
        self.tree.heading("progress", text="비고")
        self.tree.column("appid", width=90, anchor="center", stretch=False)
        self.tree.column("name", width=430, anchor="w")
        self.tree.column("status", width=110, anchor="center", stretch=False)
        self.tree.column("progress", width=280, anchor="w")
        vs = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vs.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vs.pack(side="right", fill="y")
        self.tree.tag_configure("ok", foreground=OKC)
        self.tree.tag_configure("bad", foreground=WARNC)
        self.tree.tag_configure("fail", foreground=BADC)
        self.tree.tag_configure("muted", foreground=MUTED)
        self.tree.bind("<Double-1>", self.open_selected)
        self.tree.bind("<Button-3>", self.context_menu)
        mid.add(table, minsize=180, stretch="always")

        logbox = tk.Frame(mid, bg=PANEL, highlightthickness=1,
                          highlightbackground="#232b3b")
        self.log = tk.Text(logbox, bg="#080a0f", fg="#b9c6d8", insertbackground=FG,
                           relief="flat", wrap="word", font=("Consolas", 9),
                           state="disabled", padx=10, pady=8)
        ls = ttk.Scrollbar(logbox, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=ls.set)
        self.log.pack(side="left", fill="both", expand=True)
        ls.pack(side="right", fill="y")
        self.log.tag_configure("ok", foreground=OKC)
        self.log.tag_configure("warn", foreground=WARNC)
        self.log.tag_configure("fail", foreground=BADC)
        self.log.tag_configure("dim", foreground=MUTED)
        mid.add(logbox, minsize=120, stretch="always")

        foot = tk.Frame(self, bg=BG)
        foot.pack(fill="x", padx=22, pady=(0, 14))
        self.prog = ttk.Progressbar(foot, mode="indeterminate", length=180)
        self.prog.pack(side="left")
        self.count_lbl = ttk.Label(foot, text="", style="Muted.TLabel")
        self.count_lbl.pack(side="left", padx=12)
        ttk.Button(foot, text="로그 저장", command=self.save_log).pack(side="right")
        ttk.Button(foot, text="폴더 열기", command=lambda: os.startfile(self.steam)).pack(
            side="right", padx=6)
        ttk.Button(foot, text="사용법", command=self.help).pack(side="right")

        self.var_restart = tk.BooleanVar(value=True)
        ttk.Checkbutton(foot, text="작업 후 Steam 재시작", variable=self.var_restart,
                        style="TCheckbutton").pack(side="right", padx=12)

    def _build_error(self):
        box = tk.Frame(self, bg=BG)
        box.pack(expand=True)
        tk.Label(box, text="Steam 설치 경로를 찾지 못했습니다.", bg=BG, fg=FG,
                 font=("Malgun Gothic", 14, "bold")).pack(pady=(0, 8))
        tk.Label(box, text="Steam 을 한 번 실행한 뒤 다시 열어주세요.", bg=BG, fg=MUTED,
                 font=("Malgun Gothic", 10)).pack()

    # ── helpers ───────────────────────────────────────
    def status_for(self, appid, node):
        lua = find_lua(self.steam, appid)
        info = acf_info(self.steam, appid)
        installed = bool(info and info[0] & 4 and info[1] > 1)
        prefix = "설치됨 · " if installed else ""
        depots = (node or {}).get("depots") or {}
        if not node:
            return "확인 불가", "appinfo 없음", "muted"
        if not depots:
            return "출시 전/불가", "공개 depot 없음", "fail"
        if not lua:
            return prefix + "보정 필요", "lua 없음", "bad"
        _a, cur = core.parse_lua(open(lua, encoding="utf-8", errors="replace").read())
        good = bool(cur) and any(d == appid for d in cur) and all(
            d == appid or (i.get("key") and i.get("key") != core.ZERO_KEY and i.get("gid"))
            for d, i in cur.items()
        )
        if good:
            return prefix + "정상", f"{len(cur)} depot", "ok"
        return prefix + "보정 필요", "키/manifest 부족", "bad"

    def log_line(self, text, tag=None):
        self.log.configure(state="normal")
        self.log.insert("end", text, tag or ())
        self.log.see("end")
        self.log.configure(state="disabled")

    def set_busy(self, busy, text=""):
        self.busy = busy
        self.badge.configure(text=text or ("작업 중…" if busy else "준비"),
                             bg="#12303a" if busy else PANEL2,
                             fg=ACCENT if busy else MUTED)
        if busy:
            self.prog.start(12)
        else:
            self.prog.stop()

    def _poll(self):
        try:
            while True:
                kind, data = self.q.get_nowait()
                if kind == "out":
                    for line in data.splitlines(True):
                        tag = None
                        if line.lstrip().startswith("[FAIL]"):
                            tag = "fail"
                        elif line.lstrip().startswith("[WARN]"):
                            tag = "warn"
                        elif line.lstrip().startswith("[OK]"):
                            tag = "ok"
                        self.log_line(line, tag)
                elif kind == "done":
                    self.set_busy(False)
                    self.refresh()
                    if data:
                        messagebox.showinfo(APP_TITLE, data, parent=self)
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def run_worker(self, fn, done_msg=""):
        if self.busy:
            return
        if not self.steam:
            return
        self.set_busy(True)
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

        def job():
            old = sys.stdout
            sys.stdout = QueueWriter(self.q)
            try:
                fn()
            except Exception:
                print("[FAIL] 예외:")
                print(traceback.format_exc())
            finally:
                sys.stdout = old
                self.q.put(("done", done_msg))

        threading.Thread(target=job, daemon=True).start()

    def selected_ids(self):
        return [int(self.tree.set(i, "appid")) for i in self.tree.selection()]

    # ── actions ───────────────────────────────────────
    def refresh(self):
        if not self.steam:
            return
        self.tree.delete(*self.tree.get_children())
        self.rows.clear()
        apps = set(core.iter_lua_apps(self.steam))
        sd = os.path.join(self.steam, "steamapps")
        if os.path.isdir(sd):
            for f in os.listdir(sd):
                m = re.fullmatch(r"appmanifest_(\d+)\.acf", f)
                if m:
                    apps.add(int(m.group(1)))
        apps = sorted(apps)

        with ThreadPoolExecutor(max_workers=8) as ex:
            nodes = dict(zip(apps, ex.map(appinfo_quiet, apps)))

        ok = bad = fail = 0
        for a in apps:
            node = nodes.get(a)
            if a not in self.titles:
                self.titles[a] = ((node or {}).get("common") or {}).get("name") or f"AppID {a}"
            status, note, tag = self.status_for(a, node)
            if tag == "ok":
                ok += 1
            elif tag == "bad":
                bad += 1
            elif tag == "fail":
                fail += 1
            if self.only_bad.get() and tag == "ok" and status.startswith("설치됨"):
                continue
            iid = self.tree.insert("", "end", values=(a, self.titles[a], status, note),
                                   tags=(tag,))
            self.rows[iid] = a
        self.count_lbl.configure(
            text=f"총 {len(apps)}개 · 정상 {ok} · 보정 {bad} · 불가 {fail}")
        self.badge.configure(text=f"정상 {ok} / 보정 {bad}",
                             bg="#12303a" if bad else PANEL2,
                             fg=ACCENT if bad else MUTED)

    def _bring_front(self):
        try:
            self.attributes("-topmost", True)
            self.after(500, lambda: self.attributes("-topmost", False))
            self.focus_force()
        except Exception:
            pass

    # ── 검색 ──────────────────────────────────────────
    def on_search_key(self, _e=None):
        if hasattr(self, "_search_job") and self._search_job:
            try:
                self.after_cancel(self._search_job)
            except Exception:
                pass
        self._search_job = self.after(350, self.do_search)

    def do_search(self):
        q = self.search_var.get().strip()
        if len(q) < 2:
            self.res_frame.pack_forget()
            return
        threading.Thread(target=self._search_worker, args=(q,), daemon=True).start()

    def _search_worker(self, q):
        items = []
        try:
            if q.isdigit():
                node = appinfo_quiet(int(q))
                if node:
                    name = ((node.get("common") or {}).get("name")) or f"AppID {q}"
                    items.append((int(q), name))
            else:
                import urllib.parse
                url = ("https://store.steampowered.com/api/storesearch/?term="
                       + urllib.parse.quote(q) + "&l=korean&cc=KR")
                req = urllib.request.Request(url, headers={"User-Agent": "SpectraFixGUI/1.0"})
                with urllib.request.urlopen(req, timeout=15) as r:
                    data = json.loads(r.read().decode("utf-8", "replace"))
                for it in (data.get("items") or [])[:25]:
                    if it.get("id") and it.get("name"):
                        items.append((int(it["id"]), it["name"]))
        except Exception:
            pass
        self.sq.put((q, items))

    def _poll_search(self):
        try:
            while True:
                q, items = self.sq.get_nowait()
                if q != self.search_var.get().strip():
                    continue
                self.res_tree.delete(*self.res_tree.get_children())
                if not items:
                    self.res_frame.pack(fill="x", padx=22, pady=(0, 8),
                                        before=self.tree.master.master)
                    self.res_tree.insert("", "end", values=("결과 없음", ""))
                else:
                    self.res_frame.pack(fill="x", padx=22, pady=(0, 8),
                                        before=self.tree.master.master)
                    for aid, name in items:
                        tag = "mine" if find_lua(self.steam, aid) else ()
                        self.res_tree.insert("", "end", values=(name, aid), tags=(tag,))
        except queue.Empty:
            pass
        self.after(120, self._poll_search)

    def add_search_selected(self):
        sel = self.res_tree.selection()
        if not sel:
            return
        if self.res_tree.set(sel[0], "appid") == "":
            return
        a = int(self.res_tree.set(sel[0], "appid"))
        self.res_tree.delete(*self.res_tree.get_children())
        self.res_frame.pack_forget()
        self.search_var.set("")
        self._add(a)

    def _add(self, appid):
        def work():
            if core.add_app(self.steam, appid, True):
                print(f"[OK] {appid} 준비 완료 — Steam에서 설치하세요.")
            if self.var_restart.get():
                core.restart_steam(self.steam)

        self.run_worker(work, f"{appid} 추가를 마쳤습니다.\nSteam에서 설치하세요.")

    def add_id(self):
        raw = self.search_var.get().strip()
        if not raw.isdigit():
            messagebox.showwarning(APP_TITLE, "숫자 AppID 를 입력하세요.", parent=self)
            return
        self.search_var.set("")
        self._add(int(raw))

    def fix_selected(self):
        ids = self.selected_ids()
        if not ids:
            messagebox.showinfo(APP_TITLE, "목록에서 게임을 선택하세요.", parent=self)
            return
        self._fix(ids)

    def fix_all(self):
        ids = [int(self.tree.set(i, "appid")) for i in self.tree.get_children()]
        if not ids:
            return
        if not messagebox.askyesno(APP_TITLE, f"{len(ids)}개 전체를 보정할까요?", parent=self):
            return
        self._fix(ids)

    def _fix(self, ids):
        steam = self.steam
        restart = self.var_restart.get()

        def work():
            for a in ids:
                p = find_lua(steam, a)
                print(f"\n=== {a} ===")
                if p:
                    core.fix_lua(steam, p, True)
                else:
                    core.add_app(steam, a, True)
            if restart:
                core.restart_steam(steam)

        self.run_worker(work, "선택한 항목의 보정을 마쳤습니다.\nSteam 에서 설치를 진행하세요.")

    def restart_steam(self):
        if not messagebox.askyesno(APP_TITLE, "Steam 을 지금 재시작할까요?\n"
                                              "실행 중인 게임은 종료됩니다.", parent=self):
            return
        try:
            subprocess.run(["taskkill", "/F", "/IM", "steam.exe", "/T"],
                           capture_output=True)
            time.sleep(4)
            subprocess.Popen([os.path.join(self.steam, "steam.exe")])
            self.log_line("[OK] Steam 재시작 요청\n", "ok")
        except Exception as e:
            messagebox.showerror(APP_TITLE, str(e), parent=self)

    def open_steam(self):
        os.startfile("steam://open/games")

    def open_selected(self, _e=None):
        sel = self.tree.selection()
        if not sel:
            return
        a = self.tree.set(sel[0], "appid")
        os.startfile(f"steam://install/{a}")

    def context_menu(self, e):
        iid = self.tree.identify_row(e.y)
        if not iid:
            return
        self.tree.selection_set(iid)
        a = self.tree.set(iid, "appid")
        m = tk.Menu(self, tearoff=0, bg=PANEL2, fg=FG, activebackground=ACCENT,
                    activeforeground="#04121a", relief="flat")
        m.add_command(label="Steam 설치 창 열기", command=lambda: os.startfile(f"steam://install/{a}"))
        m.add_command(label="게임 폴더 열기", command=lambda: self._open_folder(a))
        m.add_separator()
        m.add_command(label="이 항목 보정", command=lambda: self._fix([int(a)]))
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    def _open_folder(self, a):
        info = acf_info(self.steam, a)
        if info and os.path.isdir(info[2]):
            os.startfile(info[2])
        else:
            messagebox.showinfo(APP_TITLE, "설치 폴더가 없습니다.", parent=self)

    def save_log(self):
        p = filedialog.asksaveasfilename(defaultextension=".txt",
                                          filetypes=[("텍스트", "*.txt")], parent=self)
        if p:
            open(p, "w", encoding="utf-8").write(self.log.get("1.0", "end"))

    def help(self):
        messagebox.showinfo(
            APP_TITLE,
            "1. Spectratick Unlocker 로 게임을 추가합니다.\n"
            "2. [전체 보정] 을 누릅니다.\n"
            "3. Steam 에서 각 게임 [설치] 를 누릅니다.\n\n"
            "· 더블클릭: Steam 설치 창\n"
            "· 우클릭: 항목 메뉴\n"
            "· Walftech 보강 시 Edge 창이 잠깐 뜹니다.\n"
            "· 출시 전 게임은 공개 depot 이 없어 설치할 수 없습니다.",
            parent=self,
        )


if __name__ == "__main__":
    App().mainloop()
