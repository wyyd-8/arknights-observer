"""卫戍协议外置只读面板。Windows + Python 3.10+（含 Tk）。"""

import ctypes
from datetime import datetime
import json
from pathlib import Path
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk, filedialog, messagebox
from match_archive import Archive, BOARD_ACTIONS, TZ

from battle import ENEMY_LABEL, EnemyKind
from battle_review import BOSS_ROUNDS, DAMAGE_NOTICES
from live_capture import listen
from rulesets import ROOT, load_rules, rules

BG, PANEL, INK, MUTED, ACCENT = "#151b22", "#202932", "#f2f5f6", "#a9bac4", "#77e2c0"
FONT = "Microsoft YaHei UI"


class Monitor:
    def __init__(self, root):
        self.root = root
        root.title("卫戍协议 · 实时观察")
        root.configure(bg=BG)
        self.queue = queue.Queue()
        self.stop = threading.Event()
        self.worker = None
        self.archive = Archive()
        self.live_segment = None
        self.view_game = None
        self.view_rules = rules()
        self.follow_live = True
        self.last_event = 0
        self.game_ids = []
        self.hint_needed = False
        self.generation = 0
        self.mode = "idle"
        samples = ROOT / "sample-events.json"
        self.replays = json.loads(samples.read_bytes()) if samples.is_file() else {"无本地示例": []}
        self.round = tk.StringVar(value="—")
        self.total = tk.StringVar(value="—")
        self.balance = tk.StringVar(value="—")
        self.status = tk.StringVar(value="等待启动")
        self.status.trace_add("write", lambda *_: self.update_title())
        self.round.trace_add("write", lambda *_: self.update_title())
        self.pin = tk.BooleanVar(value=False)
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(
            "TCombobox",
            fieldbackground=PANEL,
            foreground=INK,
            background=BG,
            arrowcolor=INK,
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", PANEL)],
            foreground=[("readonly", INK)],
        )
        body = tk.Frame(root, bg=BG, padx=16, pady=14)
        body.pack(fill="both", expand=True)
        top = tk.Frame(body, bg=BG)
        top.pack(fill="x")
        self.label(top, "卫戍协议", 19).pack(side="left")
        tk.Checkbutton(
            top,
            text="置顶",
            variable=self.pin,
            command=lambda: root.attributes("-topmost", self.pin.get()),
            bg=BG,
            fg=MUTED,
            selectcolor=PANEL,
            activebackground=BG,
            activeforeground=INK,
        ).pack(side="right")
        self.label(top, self.status, 10, ACCENT).pack(side="right", padx=12)
        nav = tk.Frame(body, bg=BG)
        nav.pack(fill="x", pady=(6, 8))
        self.games = ttk.Combobox(nav, state="readonly", width=35, postcommand=self.refresh_games)
        self.games.pack(side="left", fill="x", expand=True)
        self.games.bind("<<ComboboxSelected>>", self.pick_game)
        self.back = ttk.Button(nav, text="返回实时", command=self.return_live)
        self.export_button = ttk.Button(nav, text="导出回放", command=self.export_game)
        self.export_button.pack(side="right", padx=(6,0))
        self.reconnect_hint = self.label(nav.master, "缺少本局开局资料，可在游戏内断线重连一次以补齐。", 10, "#ffd278")
        metrics = tk.Frame(body, bg=PANEL, padx=12, pady=6)
        metrics.pack(fill="x")
        self.label(metrics, "回合", 11, MUTED, PANEL).pack(side="left")
        self.label(metrics, self.round, 22, INK, PANEL).pack(side="left", padx=7)
        self.phase_title = tk.StringVar()
        self.label(metrics, self.phase_title, 11, ACCENT, PANEL).pack(side="left")
        self.label(metrics, self.balance, 15, INK, PANEL).pack(side="right")
        self.label(metrics, "资金", 10, MUTED, PANEL).pack(side="right", padx=6)
        work = tk.Frame(body, bg=BG)
        work.pack(fill="both", expand=True, pady=(10,0))
        feed = tk.Frame(work, bg=BG)
        rail = tk.Frame(work, bg=BG)
        battles = tk.Frame(rail, bg=BG)
        battles.pack(fill="x")
        battles.columnconfigure(0, weight=2)
        enemies_col = tk.Frame(battles, bg=BG)
        enemies_col.grid(row=0, column=0, sticky="nsew")
        enemy_header = tk.Frame(enemies_col, bg=BG)
        enemy_header.pack(fill="x")
        self.label(enemy_header, "本轮敌人明细", 11).pack(side="left")
        self.label(enemy_header, self.total, 10, MUTED).pack(side="right")
        self.enemies = self.textbox(enemies_col, 6, True)
        self.enemies.tag_configure("reward", foreground="#ffd278")
        self.enemies.tag_configure("source", foreground=ACCENT, spacing1=3)
        self.review_panel = tk.Frame(battles, bg=BG)
        self.review_panel.grid(row=1, column=0, sticky="nsew", pady=(6,0))
        review_header = tk.Frame(self.review_panel, bg=BG)
        review_header.pack(fill="x")
        self.label(review_header, "战斗回顾", 11).pack(side="left")
        self.review_picker = ttk.Combobox(review_header, state="readonly", width=7)
        self.review_picker.pack(side="right")
        self.review_picker.bind("<<ComboboxSelected>>", self.show_review)
        self.label(self.review_panel, "玩家播报", 9, MUTED).pack(anchor="w")
        self.review_notices = self.textbox(self.review_panel, 2)
        self.ranking_title = tk.StringVar(value="本机对 Boss 伤害")
        self.label(self.review_panel, self.ranking_title, 9, MUTED).pack(anchor="w")
        self.review_ranking = self.textbox(self.review_panel, 5)
        rank_font = tkfont.Font(root=root, font=self.review_ranking.cget("font"))
        share_width = rank_font.measure("  100.00%")
        def resize_ranking(event):
            right = max(share_width + 2, event.width - 24)
            self.review_ranking.configure(tabs=(right-share_width, "right", right, "right"))
        self.review_ranking.bind("<Configure>", resize_ranking)
        self.label(feed, "操作记录", 11).pack(anchor="w", pady=(0, 4))
        self.log = self.textbox(feed, 8, True)
        log_font = tkfont.Font(root=root, font=self.log.cget("font"))
        gap = log_font.measure("  ")
        stops = []
        offset = 0
        for column in ("00:00:00", "联防前漏怪"):
            offset += log_font.measure(column) + gap
            stops.append(offset)
        self.log.configure(tabs=tuple(stops), tabstyle="tabular", wrap="char")
        self.log.tag_configure("operation", lmargin2=stops[-1], spacing1=3)
        self.log.tag_configure("shelf", lmargin2=stops[-1], foreground=MUTED)
        self.log.tag_configure("round", foreground=ACCENT, spacing1=6, spacing3=3)
        self.log.tag_configure("phase", foreground=MUTED, spacing1=4)
        header = tk.Frame(rail, bg=BG)
        header.pack(fill="x", pady=(10, 4))
        self.label(header, "盟约快照", 11).pack(side="left")
        self.bond_notice = tk.StringVar()
        self.label(header, self.bond_notice, 9, MUTED).pack(side="left", padx=6)
        self.bond_choice = tk.StringVar(value="我")
        self.bond_picker = ttk.Combobox(
            header, state="readonly", width=18, textvariable=self.bond_choice
        )
        self.bond_picker.pack(side="right")
        self.bond_picker.bind("<<ComboboxSelected>>", self.select_bond_player)
        self.bonds = self.textbox(rail, 5, True)
        name_width = max(log_font.measure(name) for name in rules().bonds.values()) + gap * 2
        status_end = name_width + log_font.measure("未激活") + gap * 2
        layers_end = status_end + log_font.measure("65535 层") + gap * 2
        self.bonds.configure(
            tabs=(name_width, status_end, layers_end), tabstyle="tabular"
        )
        self.bonds.tag_configure("round", foreground=ACCENT, spacing1=6, spacing3=3)
        self.bonds.tag_configure("phase", foreground=MUTED, spacing1=4, spacing3=2)
        bar = tk.Frame(body, bg=BG)
        bar.pack(side="bottom", before=work, fill="x", pady=(6, 0))
        self.coverage = tk.StringVar(value="尚无对局记录")
        ttk.Button(body, textvariable=self.coverage, command=self.show_segments).pack(side="bottom", before=work, fill="x", pady=(6,0))
        self.layout_wide = None
        tabs = tk.Frame(rail, bg=BG)
        self.side_tab = tk.StringVar(value="敌情")
        tab_buttons = {}
        def arrange_rail():
            narrow = self.layout_wide is False
            boss = self.review_round is not None
            if not boss and self.side_tab.get()=="战斗回顾":
                self.side_tab.set("敌情")
            for widget in (tabs, battles, header, self.bonds.master):
                widget.pack_forget()
            if narrow:
                tabs.pack(fill="x", pady=(0,4))
                tab_buttons["战斗回顾"].pack_forget()
                if boss:
                    tab_buttons["战斗回顾"].pack(side="left")
            selected = self.side_tab.get()
            if not narrow or selected!="盟约":
                battles.pack(fill="x")
            enemies_col.grid_remove()
            self.review_panel.grid_remove()
            if not narrow or selected=="敌情":
                enemies_col.grid()
            if boss and (not narrow or selected=="战斗回顾"):
                self.review_panel.grid()
            if not narrow or selected=="盟约":
                header.pack(fill="x", pady=(6,2))
                self.bonds.master.pack(fill="both", expand=True)
        self.arrange_rail = arrange_rail
        for name in ("敌情","盟约","战斗回顾"):
            button = ttk.Radiobutton(tabs,text=name,value=name,variable=self.side_tab,command=arrange_rail)
            button.pack(side="left", padx=3)
            tab_buttons[name] = button
        def layout(event):
            wide = event.width >= 760
            if wide == self.layout_wide:
                return
            self.layout_wide = wide
            feed.grid(row=0, column=0, sticky="nsew")
            rail.grid(row=0 if wide else 1, column=1 if wide else 0, sticky="nsew",
                      padx=(12 if wide else 0,0), pady=(0 if wide else 6,0))
            work.columnconfigure(0, weight=3, uniform="main" if wide else "")
            work.columnconfigure(1, weight=2 if wide else 0, uniform="main" if wide else "")
            work.rowconfigure(0, weight=3)
            work.rowconfigure(1, weight=0 if wide else 2)
            arrange_rail()
        work.bind("<Configure>", layout)
        self.live = tk.Button(
            bar,
            text="启动实时监听",
            command=self.start_live,
            bg=ACCENT,
            fg=BG,
            relief="flat",
            padx=8,
            pady=4,
            font=(FONT, 10),
        )
        self.live.pack(side="left")
        self.sample = tk.StringVar(value=next(iter(self.replays)))
        ttk.Combobox(
            bar,
            values=list(self.replays),
            textvariable=self.sample,
            state="readonly",
            width=14,
        ).pack(side="right", padx=(4, 0))
        tk.Button(
            bar,
            text="回放",
            command=self.replay,
            relief="flat",
            bg=PANEL,
            fg=INK,
            padx=8,
            pady=4,
        ).pack(side="right")
        ttk.Button(bar, text="打开回放文件", command=self.open_game).pack(side="left", padx=4)
        self.clear()
        self.refresh_games()
        if self.game_ids:
            self.show_game(self.game_ids[0])
            self.status.set("查看历史对局")
        root.update_idletasks()
        available = root.winfo_screenheight() - 90
        root.geometry(f"{min(940, root.winfo_screenwidth()-32)}x{min(available, 690)}")
        root.minsize(410, min(available, 590))
        root.after(80, self.drain)
        root.protocol("WM_DELETE_WINDOW", self.close)

    def label(self, parent, value, size, color=INK, bg=BG):
        config = (
            {"textvariable": value}
            if isinstance(value, tk.Variable)
            else {"text": value}
        )
        return tk.Label(
            parent, **config, font=(FONT, size), fg=color, bg=bg, anchor="w"
        )

    def update_title(self):
        number = self.round.get()
        suffix = f" · R{number}" if number != "—" else ""
        self.root.title(f"卫戍协议 · {self.status.get()}{suffix}")

    def textbox(self, parent, height, expand=False):
        frame = tk.Frame(parent, bg=PANEL)
        frame.pack(fill="both", expand=expand)
        box = tk.Text(
            frame,
            height=height,
            width=1,
            wrap="word",
            bg=PANEL,
            fg=INK,
            font=(FONT, 10),
            relief="flat",
            padx=9,
            pady=5,
            state="disabled",
        )
        scroll = ttk.Scrollbar(frame, command=box.yview)
        scroll.pack(side="right", fill="y")
        box.configure(yscrollcommand=scroll.set)
        box.pack(side="left", fill="both", expand=True)
        return box

    def replace(self, box, text):
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("end", text)
        box.configure(state="disabled")

    def clear(self):
        self.reconnect_hint.pack_forget()
        self.review_panel.grid_remove()
        self.review_panel.master.columnconfigure(1, weight=0)
        self.review_history = {}
        self.review_round = None
        self.arrange_rail()
        self.review_picker.set("")
        self.review_picker.configure(values=())
        self.review_shown = None
        for v in (self.round, self.total, self.balance):
            v.set("—")
        self.replace(self.enemies, "等待本轮敌人清单")
        self.replace(self.log, "")
        self.shown = None
        self.phase_title.set("")
        self.log_round = None
        self.log_phases = {}
        self.bond_history = {}
        self.bond_seats = ()
        self.bond_owner = None
        self.displayed_bond_seat = None
        self.selected_bond_seat = None
        self.bond_picker.configure(values=())
        self.bond_choice.set("我")
        self.bond_notice.set("")
        self.replace(self.bonds, "等待盟约快照")

    def update_review(self, number, snapshot):
        if snapshot:
            self.review_history[snapshot[0]] = snapshot
        if number not in BOSS_ROUNDS and number not in self.review_history:
            if self.review_round is not None:
                self.review_panel.grid_remove()
                self.review_panel.master.columnconfigure(1, weight=0)
                self.review_round = None
                self.arrange_rail()
            return
        if number != self.review_round:
            self.review_round = number
            self.review_history.setdefault(number, None)
            rounds = sorted(self.review_history)
            self.review_picker.configure(values=[f"R{r}" for r in rounds])
            self.review_picker.current(rounds.index(number))
            self.review_panel.master.columnconfigure(0, weight=1)
            self.arrange_rail()
        self.show_review()

    def show_review(self, event=None):
        label = self.review_picker.get()
        if not label:
            return
        snapshot = self.review_history.get(int(label[1:]))
        notices, ranking = snapshot[1:3] if snapshot else ((), ())
        notices = tuple(row for row in notices if row[2] in DAMAGE_NOTICES.values())
        state = (label, notices, ranking)
        previous = self.review_shown
        if state == previous:
            return
        self.review_shown = state
        switched = not previous or previous[0] != label
        if switched or previous[1] != notices:
            messages = [f"{datetime.fromtimestamp(ts, TZ):%H:%M:%S}  {who}  {message}"
                        for ts, who, message in notices]
            bottom = self.review_notices.yview()[1] >= 0.999
            first = self.review_notices.index("@0,0")
            self.replace(self.review_notices, "\n".join(messages) or "暂无战斗播报")
            if switched or bottom:
                self.review_notices.see("end")
            else:
                self.review_notices.yview(first)
        total = sum(amount for _, amount in ranking)
        header = f"本机对 Boss 已记录伤害　{total:,}" if snapshot else "本机对 Boss 伤害"
        self.ranking_title.set(header)
        if switched or previous[2] != ranking:
            rows = []
            for rank, (name, amount) in enumerate(ranking, 1):
                share = f"{amount/total:.2%}" if total else "—"
                rows.append(f"{rank}. {name}\t{amount:,}\t{share}")
            first = self.review_ranking.index("@0,0")
            self.replace(self.review_ranking, "\n".join(rows) or "等待本机伤害记录")
            self.review_ranking.yview("1.0" if switched else first)

    def select_bond_player(self, event=None):
        index = self.bond_picker.current()
        if 0 <= index < len(self.bond_seats):
            self.selected_bond_seat = self.bond_seats[index]
            self.show_bond_history(self.selected_bond_seat)

    def update_bond_players(self, players, own, seats):
        available = set(self.bond_seats) | set(seats)
        if own is not None:
            available.add(own)
        available.update(i for i, label in enumerate(players, 1) if label != f"{i} 号位")
        if not available:
            return
        ordered = tuple(sorted(available, key=lambda seat: (seat != own, seat)))
        labels = tuple(self.bond_player_label(seat, own, players) for seat in ordered)
        self.bond_seats = ordered
        if tuple(self.bond_picker["values"]) != labels:
            self.bond_picker.configure(values=labels)
        seat = self.selected_bond_seat if self.selected_bond_seat in available else ordered[0]
        self.bond_picker.current(ordered.index(seat))

    @staticmethod
    def bond_player_label(seat, own, players):
        if 1 <= seat <= len(players):
            return players[seat-1]
        if seat == 0:
            return "我"
        return f"{seat} 号位" + ("（我）" if seat == own else "")

    def show_bond_history(self, seat, keep_scroll=False):
        self.displayed_bond_seat = seat
        log = self.bonds
        top = log.index("@0,0")
        at_bottom = log.yview()[1] >= 0.999
        history = self.bond_history.get(seat, {})
        log.configure(state="normal")
        log.delete("1.0", "end")
        if not history:
            log.insert("end", "等待盟约快照")
        last_round = None
        for (number, phase), (stamp, states) in sorted(
            history.items(), key=lambda item: (item[0][0], item[0][1] != "战前")
        ):
            if number != last_round:
                log.insert("end", f"────  第 {number} 回合  ────\n", "round")
                if phase != "战前":
                    log.insert("end", "── 战前\t未采集\n", "phase")
                last_round = number
            moment = datetime.fromtimestamp(stamp, TZ)
            log.insert("end", f"── {phase}\t{moment:%H:%M:%S}\n", "phase")
            if states is None:
                log.insert("end", "未采集\n")
                continue
            visible = [(name, data) for name, data in states.items()
                       if data[0] or data[1] >= 20 or (data[2] > 0 and data[1] > 0)]
            if not visible:
                log.insert("end", "暂无符合显示条件的盟约\n")
            for name, (active, stacks, members) in sorted(visible, key=lambda item: item[1], reverse=True):
                status = "已激活" if active else "未激活"
                log.insert("end", f"{name}\t{status}\t{stacks} 层\t{members} 人\n")
        log.configure(state="disabled")
        if keep_scroll and not at_bottom:
            log.yview(top)
        else:
            log.see("end")

    def record_bonds(self, stamp, seat, label, number, phase, states):
        history = self.bond_history.setdefault(seat, {})
        if (number, phase) in history:
            return
        history[number, phase] = (stamp, states)

    def halt(self):
        self.generation += 1
        self.stop.set()
        self.reconnect_hint.pack_forget()
        self.mode = "idle"
        self.live_segment = None
        self.hint_needed = False
        self.back.pack_forget()
        self.refresh_games()
        self.live.configure(text="启动实时监听")

    def close(self):
        self.halt()
        self.archive.db.close()
        self.root.destroy()

    def show_enemies(self, counts, rows, relay, players):
        snapshot = (counts, rows, relay, players)
        if self.shown == snapshot:
            return
        self.shown = snapshot
        box = self.enemies
        box.configure(state="normal")
        box.delete("1.0", "end")
        source = None
        for seat, key, n, kind in rows:
            if seat != source:
                player = players[seat-1] if players else f"{seat} 号位"
                box.insert("end", f"{player}漏怪\n", "source")
                source = seat
            label = ENEMY_LABEL[kind]
            prefix = f"{label}　" if label else ""
            box.insert("end", f"{prefix}{self.view_rules.enemies.get(key, key)}    × {n}\n",
                       "reward" if kind == EnemyKind.REWARD else ())
        if not rows:
            box.insert("end", "等待联防敌人清单" if relay else "等待本轮敌人清单")
        box.configure(state="disabled")

    def log_entry(self, number, phase, line, clock):
        log = self.log
        pos = "end-1c"
        if number is not None and self.log_round is not None and number < self.log_round:
            # Settlement can arrive after a shop snapshot already opened the next round.
            pos = log.search(f"────  第 {number+1} 回合  ────", "1.0", stopindex="end")
            if not pos:
                return
        if number is not None and number not in self.log_phases:
            log.insert(pos, f"────  第 {number} 回合  ────\n", "round")
            self.log_round = max(number, self.log_round or number)
            self.log_phases[number] = None
        # A right-gravity mark advances over each inserted fragment, even for late results.
        log.mark_set("entry", pos)
        if phase and self.log_phases.get(number) != phase:
            log.insert("entry", f"── {phase} ──\n", "phase")
            self.log_phases[number] = phase
        if line:
            first, _, shelf = line.partition("\n")
            action, *fields = first.split("\t")
            detail = "　".join(field for field in fields if field)
            log.insert("entry", f"{clock}\t{action}\t{detail}\n", "operation")
            if shelf:
                log.insert("entry", "\t\t" + shelf.replace("\t", "　") + "\n", "shelf")

    def render(self, event):
        stamp, number, money, counts, lines, *extra = event
        self.update_review(number, extra[7] if len(extra) > 7 else None)
        players = extra[4] if len(extra) > 4 else ()
        own = extra[5] if len(extra) > 5 else self.bond_owner
        lines = [line for line in lines if not line.startswith(BOARD_ACTIONS)]
        snapshots = {int(s): states for s, states in extra[6].items()} if len(extra) > 6 else {}
        snapshot = extra[0] if extra else None
        if snapshot and not snapshots:
            # Legacy replays recorded only the local player.
            local = next((i for i, name in enumerate(players, 1) if name.endswith("（我）")), 0)
            own = local if own is None else own
            snapshots[own] = snapshot[2]
        self.bond_owner = own
        self.update_bond_players(players, own, snapshots)
        if snapshot:
            for seat, states in snapshots.items():
                label = self.bond_player_label(seat, own, players)
                self.record_bonds(stamp, seat, label, *snapshot[:2], states)
        index = self.bond_picker.current()
        if index >= 0:
            seat = self.bond_seats[index]
            if seat != self.displayed_bond_seat or seat in snapshots:
                self.show_bond_history(seat, keep_scroll=(seat == self.displayed_bond_seat))
        self.round.set(number if number is not None else "—")
        self.balance.set(money if money is not None else "—")
        self.total.set(f"{sum(counts.values())} 只" if counts else "—")
        rows = extra[1] if len(extra) > 1 else [(None, k, n, False) for k, n in counts.items()]
        phase = extra[2] if len(extra) > 2 else None
        entries = extra[3] if len(extra) > 3 else ()
        self.phase_title.set({2:"轮选",3:"休整",4:"战斗",5:"联防",6:"领袖战",7:"终局"}.get(phase,""))
        self.show_enemies(counts, rows, phase == 5, players)
        new_round = number is not None and number != self.log_round
        if new_round or lines or entries:
            self.log.configure(state="normal")
            time_label = datetime.fromtimestamp(stamp, TZ).strftime("%H:%M:%S")
            for event_round, stage, line in entries:
                self.log_entry(event_round, stage, line, time_label)
            if new_round:
                self.log_entry(number, None, "", time_label)
            stage = {2: "轮选", 3: "休整", 4: "战斗", 5: "联防", 6: "战斗"}.get(phase)
            for line in lines:
                self.log_entry(number, stage, line, time_label)
            self.log.configure(state="disabled")
            self.log.see("end")

    def replay(self):
        if self.mode == "live":
            messagebox.showinfo("实战样本", "请先停止监听，或在顶部选择已记录的对局。", parent=self.root)
            return
        self.halt()
        self.clear()
        self.mode = "replay"
        self.view_game = None
        self.games.set("内置样本")
        self.coverage.set("内置观察窗样本")
        self.export_button.state(["disabled"])
        gen = self.generation
        label = self.sample.get()
        data = self.replays[label]

        def step(index):
            if gen != self.generation:
                return
            self.render(data[index])
            if index + 1 == len(data):
                self.status.set(f"回放结束 · {label}")
            else:
                delay = min(
                    1000, max(100, int(100 * (data[index + 1][0] - data[index][0])))
                )
                self.root.after(delay, step, index + 1)

        self.status.set(f"实战样本回放 · {label}")
        step(0)

    def start_live(self):
        if self.mode == "live":
            self.halt()
            self.status.set("实时监听已停止")
            return
        if not ctypes.windll.shell32.IsUserAnAdmin():
            exe = Path(sys.executable).with_name("pythonw.exe")
            args = subprocess.list2cmdline([str(Path(__file__).resolve()), "--live"])
            result = ctypes.windll.shell32.ShellExecuteW(
                None, "runas", str(exe), args, str(ROOT), 1
            )
            if result > 32:
                self.close()
            else:
                self.status.set("实时监听需要管理员权限 · 可重试或查看回放")
            return
        self.halt()
        self.clear()
        self.mode = "live"
        self.follow_live = True
        self.live_segment = self.view_game = None
        self.refresh_games()
        self.live.configure(text="停止监听")
        self.status.set("正在识别游戏连接")
        gen = self.generation
        self.stop = threading.Event()
        stop = self.stop

        def publish(action, value):
            self.queue.put((gen, action, value))

        def worker():
            try:
                listen(stop, publish)
            except Exception as e:
                publish("error", str(e))

        self.worker = threading.Thread(target=worker, daemon=True)
        self.worker.start()

    def refresh_games(self):
        groups = {}
        for part in self.archive.segments():
            groups.setdefault(part["game"], []).append(part)
        self.game_ids = list(reversed(groups))
        labels = []
        for game in self.game_ids:
            parts = groups[game]
            first, last = parts[0], parts[-1]
            start = datetime.fromtimestamp(first["start"], TZ)
            label = next((p["mode"] for p in parts if " · " in p["mode"]),
                         next((p["mode"] for p in parts if p["mode"]), "卫戍对局"))
            mode, _, difficulty = label.partition(" · ")
            state = ("已结算" if last["terminal"] else "记录中" if self.mode=="live" and last["id"]==self.live_segment
                     else "记录中断")
            labels.append(f"{start:%m/%d %H:%M}　{mode} · {state} · {difficulty or '难度未记录'}")
        self.games.configure(values=labels)
        if self.view_game in self.game_ids:
            self.games.current(self.game_ids.index(self.view_game))
        else:
            self.games.set("等待实时对局" if self.mode=="live" else "选择对局")
        self.export_button.state(["!disabled" if self.view_game in groups else "disabled"])
        if self.view_game in groups:
            parts = groups[self.view_game]
            text = self.coverage_text(parts)
            i = self.game_ids.index(self.view_game)
            if (i+1<len(self.game_ids) and (parts[0]["first_round"] or 0)>1
                    and not groups[self.game_ids[i+1]][-1]["terminal"] and parts[0]["id"]==parts[0]["game"]
                    and parts[0]["checked"] != 2):
                text += " · 片段归属待确认"
            self.coverage.set(text + "　▾")
        elif self.mode != "replay":
            self.coverage.set("尚无对局记录")

    @staticmethod
    def coverage_text(parts):
        ranges = []
        for p in parts:
            a, b = p["first_round"], p["last_round"]
            if a:
                ranges.append(f"R{a}" if a==b else f"R{a}–R{b}")
        label = "已记录 " + "、".join(ranges) if ranges else "等待首个回合"
        if len(parts)>1:
            label += f" · {len(parts)} 个连接片段"
        if parts[0]["first_round"] and parts[0]["first_round"]>1:
            label += " · 中途接入"
        for a,b in zip(parts,parts[1:]):
            if a["last_round"] and b["first_round"] and b["first_round"]>a["last_round"]+1:
                label += f" · 缺 R{a['last_round']+1}–R{b['first_round']-1}"
        return label

    def show_game(self, game):
        self.clear()
        self.view_game = game
        self.view_rules = load_rules(self.archive.read_version(game))
        self.last_event = 0
        for self.last_event, event in self.archive.events(game):
            self.render(event)
        self.refresh_games()
        self.sync_hint()

    def pick_game(self, event=None):
        index = self.games.current()
        if index < 0:
            return
        if self.mode == "replay":
            self.halt()
            self.status.set("查看历史对局")
        game = self.game_ids[index]
        latest = self.archive.segments(game)[-1]
        self.follow_live = self.mode != "live" or latest["id"] == self.live_segment
        self.show_game(game)
        if self.mode == "live" and not self.follow_live:
            self.back.pack(side="right")
        else:
            self.back.pack_forget()

    def return_live(self):
        self.follow_live = True
        self.back.pack_forget()
        if self.live_segment:
            row = self.archive.db.execute("SELECT game FROM segments WHERE id=?", (self.live_segment,)).fetchone()
            self.show_game(row["game"])
        else:
            self.clear()
            self.view_game = None
            self.refresh_games()

    def sync_hint(self):
        if self.hint_needed and self.follow_live and self.mode == "live":
            self.reconnect_hint.pack(after=self.games.master, fill="x")
        else:
            self.reconnect_hint.pack_forget()

    def show_segments(self):
        if not self.view_game:
            return
        parts = self.archive.segments(self.view_game)
        if not parts:
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("记录片段")
        dialog.transient(self.root)
        selected = tk.Listbox(dialog, width=55, height=min(8,len(parts)), exportselection=False)
        selected.pack(fill="both", expand=True, padx=12, pady=10)
        for p in parts:
            start = datetime.fromtimestamp(p["start"],TZ)
            end = datetime.fromtimestamp(p["last"],TZ)
            selected.insert("end", f"{start:%m/%d %H:%M:%S} – {end:%H:%M:%S}　R{p['first_round'] or '—'} → R{p['last_round'] or '—'}")
        selected.selection_set(0)
        def change(join):
            chosen = selected.curselection()
            if not chosen:
                return
            segment = parts[chosen[0]]["id"]
            try:
                self.archive.regroup(segment, join)
            except ValueError as exc:
                messagebox.showinfo("片段归属",str(exc),parent=dialog)
                return
            dialog.destroy()
            if self.follow_live and self.mode=="live":
                self.return_live()
            else:
                game = self.archive.db.execute("SELECT game FROM segments WHERE id=?", (segment,)).fetchone()[0]
                self.show_game(game)
        ttk.Button(dialog,text="接续上一局",command=lambda:change(True)).pack(side="left",padx=10,pady=6)
        ttk.Button(dialog,text="从所选片段另存一局",command=lambda:change(False)).pack(side="right",padx=10,pady=6)

    def export_game(self):
        if not self.view_game:
            return
        parts = self.archive.segments(self.view_game)
        start = datetime.fromtimestamp(parts[0]["start"],TZ)
        anonymous = messagebox.askyesnocancel("导出回放", "匿名分享这场对局？\n匿名版使用座位号和相对时间。选择「否」可普通导出。",
                                              parent=self.root)
        if anonymous is None:
            return
        target = filedialog.asksaveasfilename(parent=self.root,title=self.coverage_text(parts),
                  initialfile="卫戍协议-匿名回放.json" if anonymous else f"卫戍协议-{start:%Y%m%d-%H%M}.json",defaultextension=".json",
                  filetypes=[("卫戍回放","*.json")])
        if target:
            try:
                data = self.archive.export(self.view_game, anonymous=anonymous)
                from tempfile import NamedTemporaryFile
                with NamedTemporaryFile("w",encoding="utf8",dir=Path(target).parent,delete=False) as out:
                    temp = Path(out.name)
                    json.dump(data,out,ensure_ascii=False,separators=(",",":"))
                temp.replace(target)
            except (ValueError,OSError) as exc:
                messagebox.showerror("导出回放",str(exc),parent=self.root)
            finally:
                if "temp" in locals():
                    temp.unlink(missing_ok=True)

    def open_game(self):
        path = filedialog.askopenfilename(parent=self.root,title="打开回放文件",filetypes=[("卫戍回放","*.json")])
        if path:
            try:
                from operation_replay import load_replay
                load_replay(Path(path))
                subprocess.Popen([sys.executable,str(ROOT/"operation_replay.py"),"--replay",path],
                                 creationflags=subprocess.CREATE_NO_WINDOW)
            except (ValueError,OSError) as exc:
                messagebox.showerror("打开回放",str(exc),parent=self.root)

    def archived(self, value):
        segment, packet, event = value
        row = self.archive.db.execute("SELECT game FROM segments WHERE id=?", (segment,)).fetchone()
        self.live_segment = segment
        if self.follow_live and self.view_game != row["game"]:
            self.show_game(row["game"])
        elif self.follow_live and event and packet > self.last_event:
            self.render(event)
            self.last_event = packet
        self.refresh_games()

    def drain(self):
        for _ in range(120):
            try:
                gen, action, value = self.queue.get_nowait()
            except queue.Empty:
                break
            if gen != self.generation:
                continue
            if action == "connection":
                self.live_segment = None
                self.refresh_games()
            elif action == "reconnect_hint":
                self.hint_needed = value
                self.sync_hint()
            elif action == "archived":
                self.archived(value)
            elif action == "event":
                self.render(value)
            elif action == "error":
                self.halt()
                self.status.set("采集出错 · " + value)
            else:
                self.status.set(value)
        self.root.after(80, self.drain)


if __name__ == "__main__":
    ctypes.windll.user32.SetProcessDPIAware()
    window = tk.Tk()
    panel = Monitor(window)
    if "--live" in sys.argv:
        window.after(150, panel.start_live)
    elif "--preview" in sys.argv:
        window.after(150, panel.replay)
    window.mainloop()
