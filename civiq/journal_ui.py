"""Daily journal screen integrated with the local CIVIQ attendance window."""

import os
import re
import tkinter as tk
from dataclasses import replace
from datetime import date, datetime
from tkinter import filedialog, messagebox, simpledialog, ttk

from .attendance import load_inputs
from .attendance_roster import JST, STATIONS, compact
from .journal import ACTIVITY_TYPES, WEEKDAYS, build_journal, names, new_activity
from .journal_clock import ONE_DAY, duty_window
from .journal_report import activity_rows, person_text, save_journal_workbook
from .journal_store import JournalStore
from .workbook import WorkbookError


def _split_names(text):
    return names(re.split(r"[,、，\n]+", text))


def _activity_key(item):
    return item.category, item.start, item.end, frozenset(map(compact, item.people))


class JournalWindow:
    def __init__(self, host):
        self.host = host
        self.root = tk.Toplevel(host.root)
        self.root.title("CIVIQ | 勤務日誌")
        self.root.geometry("1040x705")
        self.root.minsize(810, 585)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.input_paths = tuple(host.paths[:2])
        self.inputs = host.inputs
        self.current = None
        self.baseline = None
        self.saved_path = None
        self.store = None
        self.source_warning = ""
        station = host.settings.get("journal_station")
        if station not in STATIONS:
            station = STATIONS[0]
        now = datetime.now(JST)
        start, _ = duty_window(now.date(), station)
        duty_date = now.date() if now >= start else now.date() - ONE_DAY
        self.day = tk.StringVar(value=duty_date.isoformat())
        self.station = tk.StringVar(value=station)
        self.title = tk.StringVar(value="勤務日誌")
        self.status = tk.StringVar(value="勤務表を読み込んでいます…")
        self.day_staff, self.night_staff = tk.StringVar(), tk.StringVar()
        self._build()
        folder = host.settings.get("journal_folder")
        if folder:
            try:
                self.store = JournalStore(folder)
            except WorkbookError as exc:
                self.source_warning = str(exc)
        self.root.after_idle(self.open_date)

    def _build(self):
        panel = ttk.Frame(self.root, padding=(24, 16))
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(4, weight=1)
        ttk.Label(panel, textvariable=self.title, style="Title.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 12))

        bar = ttk.Frame(panel)
        bar.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        ttk.Button(bar, text="前日", command=lambda: self.move(-1)).pack(side="left")
        date_entry = ttk.Entry(bar, textvariable=self.day, width=13)
        date_entry.pack(side="left", padx=5)
        date_entry.bind("<Return>", lambda _: self.open_date())
        ttk.Button(bar, text="翌日", command=lambda: self.move(1)).pack(side="left", padx=(0, 10))
        station = ttk.Combobox(bar, width=20, textvariable=self.station, state="readonly", values=STATIONS)
        station.pack(side="left", padx=(0, 8))
        station.bind("<<ComboboxSelected>>", lambda _: self.open_date())
        ttk.Button(bar, text="表示", command=self.open_date).pack(side="left")
        ttk.Button(bar, text="出動を再読込", command=self.refresh_dispatch).pack(side="right")

        staff = ttk.Frame(panel)
        staff.grid(row=2, column=0, sticky="ew", pady=(1, 11))
        staff.columnconfigure(1, weight=1)
        ttk.Label(staff, text="日勤の勤務者").grid(row=0, column=0, sticky="w", padx=(0, 10), pady=3)
        ttk.Entry(staff, textvariable=self.day_staff).grid(row=0, column=1, sticky="ew")
        ttk.Label(staff, text="夜勤の勤務者").grid(row=1, column=0, sticky="w", padx=(0, 10), pady=3)
        ttk.Entry(staff, textvariable=self.night_staff).grid(row=1, column=1, sticky="ew")

        actions = ttk.Frame(panel)
        actions.grid(row=3, column=0, sticky="ew", pady=(0, 4))
        ttk.Button(actions, text="業務・出動を追加", command=lambda: self.activity_dialog()).pack(side="left")
        ttk.Button(actions, text="行を編集", command=self.edit_activity).pack(side="left", padx=5)
        ttk.Button(actions, text="行を外す", command=self.remove_activity).pack(side="left")
        self.confirm_button = ttk.Button(actions, text="要確認", command=self.show_warnings)
        self.confirm_button.pack(side="right")

        table = ttk.Frame(panel)
        table.grid(row=4, column=0, sticky="nsew")
        table.rowconfigure(0, weight=1)
        table.columnconfigure(0, weight=1)
        keys = ("kind", "start", "end", "vehicle", "staff", "detail", "source")
        self.tree = ttk.Treeview(table, columns=keys, show="headings", selectmode="browse", height=5)
        self.tree.grid(row=0, column=0, sticky="nsew")
        self.tree.bind("<Double-1>", lambda _: self.edit_activity())
        for key, label, width in zip(keys, ("業務区分", "開始", "終了", "車両", "従事者", "活動内容", "入力元"),
                                     (84, 116, 116, 130, 172, 190, 123)):
            self.tree.heading(key, text=label, anchor="w")
            self.tree.column(key, width=width, minwidth=width // 2, stretch=key in ("staff", "detail"))
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=scroll.set)

        ttk.Label(panel, text="引継ぎ・補足").grid(row=5, column=0, sticky="w", pady=(9, 3))
        self.notes = tk.Text(panel, height=3, wrap="word", font=("Yu Gothic UI", 11), undo=True)
        self.notes.grid(row=6, column=0, sticky="ew")

        bottom = ttk.Frame(panel)
        bottom.grid(row=7, column=0, sticky="ew", pady=(11, 4))
        ttk.Button(bottom, text="保存先", command=self.choose_folder).pack(side="left")
        ttk.Button(bottom, text="訂正履歴", command=self.show_history).pack(side="left", padx=5)
        self.open_button = ttk.Button(bottom, text="Excelを開く", command=self.open_saved, state="disabled")
        self.open_button.pack(side="right", padx=(6, 0))
        self.save_button = ttk.Button(bottom, text="保存してExcelを作成", style="Primary.TButton",
                                      command=self.save, state="disabled")
        self.save_button.pack(side="right")
        ttk.Label(panel, textvariable=self.status, style="Muted.TLabel", wraplength=725).grid(
            row=8, column=0, sticky="w", pady=(5, 0),
        )
        self.root.bind("<Control-s>", lambda _: self.save())

    def _fetch(self):
        try:
            self.inputs = load_inputs(*self.input_paths)
            self.source_warning = ""
        except WorkbookError as exc:
            if not self.input_paths[1]:
                raise
            self.inputs = load_inputs(self.input_paths[0])
            self.source_warning = f"勤務表のみ表示中。出動の読取を確認してください。{exc}"

    def _snapshot(self):
        return replace(
            self.current, day_staff=_split_names(self.day_staff.get()), night_staff=_split_names(self.night_staff.get()),
            notes=self.notes.get("1.0", "end-1c").strip(),
        )

    def _may_leave(self):
        if self.current is None or self._snapshot() == self.baseline:
            return True
        return messagebox.askyesno("日誌の編集", "未保存の変更があります。この変更を取り消して進みますか？", parent=self.root)

    def move(self, days):
        try:
            self.day.set((date.fromisoformat(self.day.get()) + days * ONE_DAY).isoformat())
        except ValueError:
            self.status.set("勤務日は YYYY-MM-DD で入力してください。")
            return
        self.open_date()

    def open_date(self):
        if not self._may_leave():
            self.day.set(self.current.day.isoformat())
            self.station.set(self.current.station)
            return
        try:
            day = date.fromisoformat(self.day.get().strip())
        except ValueError:
            self.status.set("勤務日は YYYY-MM-DD で入力してください。")
            return
        station = self.station.get()
        try:
            saved = self.store.load(day, station) if self.store else None
            if saved is None:
                if self.inputs is None:
                    self._fetch()
                saved = build_journal(day, station, self.inputs.roster, self.inputs.dispatch)
        except (WorkbookError, ValueError) as exc:
            self.status.set(str(exc))
            return
        self._render(saved, baseline=True)
        label = f"保存済み・第{saved.revision}版" if saved.revision else "勤務表から下書きを作成しました"
        if not saved.dispatch_hash and not self.input_paths[1]:
            label += "　出動Excelは未選択です"
        self.status.set(f"{label}　{self.source_warning}".strip())

    def _render(self, journal, baseline=False):
        self.current = journal
        self.day.set(journal.day.isoformat())
        self.station.set(journal.station)
        self.title.set(f"{journal.day:%Y年%m月%d日}（{WEEKDAYS[journal.day.weekday()]}）勤務日誌")
        self.day_staff.set(person_text(journal.day_staff))
        self.night_staff.set(person_text(journal.night_staff))
        self.notes.delete("1.0", "end")
        self.notes.insert("1.0", journal.notes)
        self._fill_activities()
        self.saved_path = None
        self.open_button.configure(state="disabled")
        self.confirm_button.configure(text=f"要確認 {len(journal.warnings)}件", state="normal" if journal.warnings else "disabled")
        self.save_button.configure(state="normal")
        if baseline:
            self.baseline = journal

    def _fill_activities(self):
        self.tree.delete(*self.tree.get_children())
        for item, row in zip(self.current.activities, activity_rows(self.current)):
            self.tree.insert("", "end", iid=item.event_id, values=row)

    def refresh_dispatch(self):
        if self.current is None:
            return
        if not self.input_paths[1]:
            self.status.set("月次画面で夜間出動Excelを選び、日誌を開き直してください。")
            return
        try:
            self._fetch()
            if not self.inputs.dispatch.source_hash:
                raise WorkbookError(self.source_warning or "夜間出動Excelを読み取れません。")
            draft = self._snapshot()
            fresh = build_journal(draft.day, draft.station, self.inputs.roster, self.inputs.dispatch)
            manual = tuple(item for item in draft.activities if not item.source)
            manual_keys = {_activity_key(item) for item in manual}
            activities = [*manual, *(item for item in fresh.activities if _activity_key(item) not in manual_keys)]
            updated = replace(draft, activities=tuple(sorted(activities, key=lambda item: item.start)),
                              warnings=fresh.warnings, dispatch_hash=fresh.dispatch_hash)
        except WorkbookError as exc:
            self.status.set(str(exc))
            return
        self._render(updated)
        self.status.set("最新の出動を取り込みました。入力した業務と勤務者の変更も表示しています。")

    def _selected(self):
        selected = self.tree.selection()
        if not selected or self.current is None:
            return None
        return next(item for item in self.current.activities if item.event_id == selected[0])

    def edit_activity(self):
        item = self._selected()
        if item is not None and item.source:
            self.status.set("Excelから取り込んだ行です。元のExcelを更新して「出動を再読込」を押してください。")
        elif item is not None:
            self.activity_dialog(item)

    def remove_activity(self):
        item = self._selected()
        if item is None:
            return
        if item.source:
            self.status.set("Excelから取り込んだ行です。元のExcelを更新して「出動を再読込」を押してください。")
        elif messagebox.askyesno("行を外す", "この業務を現在の下書きから外しますか？", parent=self.root):
            self.current = replace(self._snapshot(), activities=tuple(a for a in self.current.activities if a != item))
            self._fill_activities()

    def activity_dialog(self, item=None):
        if self.current is None:
            return
        dialog = tk.Toplevel(self.root)
        dialog.transient(self.root)
        dialog.title("業務・出動を記録")
        box = ttk.Frame(dialog, padding=16)
        box.pack(fill="both", expand=True)
        category = tk.StringVar(value=item.category if item else "救急")
        starts = tk.StringVar(value=f"{item.start:%H:%M}" if item else "")
        ends = tk.StringVar(value=f"{item.end:%H:%M}" if item else "")
        next_day = tk.BooleanVar(value=bool(item and item.start.date() != self.current.day))
        detail = tk.StringVar(value=item.detail if item else "")
        vehicle = tk.StringVar(value=item.vehicle if item else "")
        extra = tk.StringVar()
        problem = tk.StringVar()
        options = names((*self._snapshot().day_staff, *self._snapshot().night_staff, *(item.people if item else ())))
        ttk.Label(box, text="業務区分").grid(row=0, column=0, sticky="w")
        ttk.Combobox(box, textvariable=category, values=ACTIVITY_TYPES, state="readonly", width=21).grid(
            row=0, column=1, sticky="ew", pady=2,
        )
        for i, (label, variable) in enumerate((
            ("開始（時:分）", starts), ("終了（時:分）", ends), ("活動内容", detail),
        ), 1):
            ttk.Label(box, text=label).grid(row=i, column=0, sticky="w", padx=(0, 13), pady=3)
            entry = ttk.Entry(box, textvariable=variable, width=29)
            entry.grid(row=i, column=1, sticky="ew")
            if i == 1:
                entry.focus_set()
        ttk.Label(box, text="車両（任意）").grid(row=4, column=0, sticky="w", pady=3)
        ttk.Entry(box, textvariable=vehicle).grid(row=4, column=1, sticky="ew")
        ttk.Checkbutton(box, text="開始は翌日", variable=next_day).grid(row=5, column=1, sticky="w", pady=3)
        ttk.Label(box, text="従事者（複数選択）").grid(row=6, column=0, sticky="nw")
        crew = tk.Listbox(box, selectmode="multiple", height=min(7, max(3, len(options))),
                          exportselection=False, font=("Yu Gothic UI", 10))
        crew.grid(row=6, column=1, sticky="ew")
        for i, name in enumerate(options):
            crew.insert("end", name)
            if item and name in item.people:
                crew.selection_set(i)
        ttk.Label(box, text="ほかの従事者").grid(row=7, column=0, sticky="w", pady=4)
        ttk.Entry(box, textvariable=extra).grid(row=7, column=1, sticky="ew")
        ttk.Label(box, textvariable=problem, wraplength=330).grid(row=8, columnspan=2, sticky="w")

        def add():
            people = tuple(options[index] for index in crew.curselection()) + _split_names(extra.get())
            try:
                record = new_activity(
                    self.current.day, self.current.station, category.get(), starts.get(), ends.get(), people,
                    detail.get(), next_day=next_day.get(), event_id=item.event_id if item else None, vehicle=vehicle.get(),
                )
            except WorkbookError as exc:
                problem.set(str(exc))
                return
            activities = sorted([*(a for a in self.current.activities if a != item), record], key=lambda a: a.start)
            self.current = replace(self._snapshot(), activities=tuple(activities))
            self._fill_activities()
            dialog.destroy()

        ttk.Button(box, text="日誌に反映", style="Primary.TButton", command=add).grid(row=9, column=1, sticky="e", pady=(8, 0))
        dialog.bind("<Control-Return>", lambda _: add())
        dialog.grab_set()

    def show_warnings(self):
        if self.current and self.current.warnings:
            messagebox.showinfo("日誌の要確認", "\n".join(self.current.warnings), parent=self.root)

    def choose_folder(self):
        selected = filedialog.askdirectory(
            parent=self.root, mustexist=True, title="勤務日誌の取扱いが許可されたローカルフォルダ",
            initialdir=str(self.store.folder) if self.store else "",
        )
        if not selected:
            return False
        try:
            store = JournalStore(selected)
            if self.current and self.current.revision and (self.store is None or store.path != self.store.path):
                raise WorkbookError("別の保存先を使う場合は、新しい日付の日誌を開いてから選んでください。")
        except WorkbookError as exc:
            self.status.set(str(exc))
            return False
        self.store = store
        self.host.settings["journal_folder"] = str(store.folder)
        self.host._remember()
        return True

    def save(self):
        if self.current is None:
            return
        if (self.day.get().strip(), self.station.get()) != (self.current.day.isoformat(), self.current.station):
            self.status.set("新しい日付や署所を表示してから保存してください。")
            return
        if self.store is None and not self.choose_folder():
            return
        try:
            saved = self.store.save(self._snapshot())
        except WorkbookError as exc:
            self.status.set(str(exc))
            return
        self._render(saved, baseline=True)
        self.host.settings["journal_station"] = saved.station
        self.host._remember()
        self.host.refresh()
        try:
            template = self.host.settings_path.with_name("journal-template.xlsx")
            self.saved_path = save_journal_workbook(saved, self.store.folder, self.input_paths, template if template.is_file() else None)
        except WorkbookError as exc:
            self.status.set(f"日誌は保存済みです。Excelの作成を再試行できます。{exc}")
            return
        self.open_button.configure(state="normal")
        self.status.set(f"{self.saved_path.name} を保存しました。")

    def open_saved(self):
        if self.saved_path:
            try:
                os.startfile(self.saved_path)
            except (AttributeError, OSError):
                self.status.set(f"保存先で {self.saved_path.name} を開いてください。")

    def show_history(self):
        if not self.store or not self.current:
            return
        try:
            history = self.store.history(self.current.day, self.current.station)
            if not history:
                self.status.set("保存すると、ここで訂正履歴を確認できます。")
                return
            labels = [f"第{revision}版　{datetime.fromisoformat(when).astimezone(JST):%m/%d %H:%M}" for revision, when in history]
            revision = simpledialog.askinteger(
                "訂正履歴", "\n".join(labels[:10]) + "\n\n開く版を入力",
                parent=self.root, minvalue=history[-1][0], maxvalue=history[0][0],
            )
            if revision is None or not self._may_leave():
                return
            picked = self.store.load(self.current.day, self.current.station, revision)
            latest = self.store.load(self.current.day, self.current.station)
            if picked and latest:
                self.baseline = latest
                self._render(replace(picked, revision=latest.revision))
                self.status.set(f"第{revision}版を表示中です。保存すると内容を新しい版として記録します。")
        except WorkbookError as exc:
            self.status.set(str(exc))

    def close(self):
        if self._may_leave():
            self.root.destroy()
