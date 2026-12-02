"""Windows-friendly monthly review. Source workbooks are always opened read-only."""

import json
import os
import queue
import tempfile
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

from .attendance import calculate_month, load_inputs
from .attendance_report import daily_rows, review_rows, save_review, summary_rows
from .journal_ui import JournalWindow
from .workbook import WorkbookError

BG, INK, MUTED, ACCENT = "#F0F4F4", "#172C33", "#435A63", "#17565A"
FONT = "Yu Gothic UI"
FILE_TYPES = [("Excel ブック", "*.xlsx *.xlsm")]
SETTINGS = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share")) / "CIVIQ" / "attendance" / "settings.json"


def read_settings(path):
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
        return {key: value for key, value in values.items() if isinstance(value, str)} if isinstance(values, dict) else {}
    except (OSError, ValueError):
        return {}


def _month_text(month):
    year, number = month.split("-")
    return f"{year}年{int(number)}月"


class AttendanceWindow:
    def __init__(self, root, settings_path=SETTINGS):
        self.root = root
        self.settings_path = settings_path
        self.settings = read_settings(settings_path)
        self.paths = [self.settings.get(key, "") for key in ("roster", "dispatch", "log")]
        self.current = self.inputs = None
        self.journal_window = None
        self.busy = False
        self.pending = queue.SimpleQueue()
        self.files = [tk.StringVar() for _ in self.paths]
        self.period = tk.StringVar()
        self.status = tk.StringVar(value="勤務実績と夜間出動のExcelを選ぶと、この画面に結果が表示されます。")
        self._build()
        self._show_files()
        if self._can_refresh():
            if all(Path(name).is_file() for name in self.paths if name):
                self.root.after_idle(self.refresh)
            else:
                self.status.set("前回の入力ファイルが見つかりません。場所を選び直してください。")

    def _build(self):
        root = self.root
        root.title("CIVIQ | 勤務・出動 月次集計")
        root.geometry("1090x710")
        root.minsize(850, 600)
        root.configure(background=BG)
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(".", font=(FONT, 11), foreground=INK)
        style.configure("TFrame", background=BG)
        style.configure("TLabel", background=BG)
        style.configure("Title.TLabel", font=(FONT, 23, "bold"), foreground=INK)
        style.configure("Muted.TLabel", foreground=MUTED)
        style.configure("Input.TLabel", font=(FONT, 11, "bold"))
        style.configure("TButton", padding=(12, 7), background="#FAFCFC", bordercolor="#B4C6C8",
                        lightcolor="#FAFCFC", darkcolor="#FAFCFC", relief="flat")
        style.map("TButton", background=[("active", "#DFEAEA"), ("disabled", "#E9EEEE")])
        style.configure("Primary.TButton", background=ACCENT, foreground="white", padding=(16, 8), borderwidth=0)
        style.map("Primary.TButton", background=[("disabled", "#CFDBDB"), ("active", "#1E6669")],
                  foreground=[("disabled", "#476065")])
        style.configure("TNotebook", background=BG, borderwidth=0)
        style.configure("TNotebook.Tab", padding=(18, 8), background="#E1EAEA")
        style.map("TNotebook.Tab", background=[("selected", "white")])
        style.configure("Treeview", rowheight=32, background="white", fieldbackground="white")
        style.configure("Treeview.Heading", font=(FONT, 10, "bold"), padding=(8, 8), background="#DFE9E9")
        style.map("Treeview", background=[("selected", ACCENT)], foreground=[("selected", "white")])

        content = ttk.Frame(root, padding=(28, 20))
        content.pack(fill="both", expand=True)
        toolbar = ttk.Frame(content)
        toolbar.pack(fill="x")
        ttk.Label(toolbar, text="CIVIQ", style="Input.TLabel").pack(side="left")
        ttk.Button(toolbar, text="勤務日誌を作る", style="Primary.TButton", command=self.open_journal).pack(side="right")
        ttk.Label(content, text="勤務・出動 月次集計", style="Title.TLabel").pack(anchor="w", pady=(1, 16))

        files = ttk.Frame(content)
        files.pack(fill="x", pady=(0, 12))
        files.columnconfigure(1, weight=1)
        self.file_buttons = []
        for i, title in enumerate(("勤務表・勤務実績", "夜間出動")):
            ttk.Label(files, text=title, style="Input.TLabel").grid(row=i, column=0, sticky="w", pady=2)
            ttk.Label(files, textvariable=self.files[i]).grid(row=i, column=1, padx=14, sticky="w")
            button = ttk.Button(files, text="ファイルを選ぶ", command=lambda n=i: self.choose(n))
            button.grid(row=i, column=2, sticky="e", pady=2)
            self.file_buttons.append(button)
        self.clear_dispatch = ttk.Button(files, text="外す", command=lambda: self.remove_input(1))
        self.clear_dispatch.grid(row=1, column=3, sticky="e", padx=(5, 0))
        self.file_buttons.append(self.clear_dispatch)
        self.log_button = ttk.Button(files, text="勤務日誌を追加（任意）", command=lambda: self.choose(2))
        self.log_button.grid(row=2, column=0, columnspan=2, sticky="w", pady=(5, 0))
        self.file_buttons.append(self.log_button)
        self.clear_log = ttk.Button(files, text="日誌を外す", command=lambda: self.remove_input(2))
        self.clear_log.grid(row=2, column=2, sticky="e", pady=(5, 0))
        self.file_buttons.append(self.clear_log)

        bar = ttk.Frame(content)
        bar.pack(fill="x", pady=(0, 12))
        ttk.Label(bar, text="対象月", style="Input.TLabel").pack(side="left")
        self.month_select = ttk.Combobox(bar, width=15, textvariable=self.period, state="disabled")
        self.month_select.pack(side="left", padx=(10, 8))
        self.month_select.bind("<<ComboboxSelected>>", lambda _: self.show_month())
        self.refresh_button = ttk.Button(bar, text="再集計", command=self.refresh, state="disabled")
        self.refresh_button.pack(side="left")
        self.save_button = ttk.Button(bar, text="照合用Excelを保存", style="Primary.TButton", command=self.save, state="disabled")
        self.save_button.pack(side="right")
        ttk.Label(content, textvariable=self.status, wraplength=785, style="Muted.TLabel").pack(
            anchor="w", fill="x", pady=(0, 9)
        )

        self.tabs = ttk.Notebook(content)
        self.tabs.pack(fill="both", expand=True)
        self.summary = self._tree("職員別", ("職員", "時間外候補（分）", "月丸め（時間）", "夜間手当候補（分）",
                                            "深夜活動（分）", "深夜勤務回数"), (165, 132, 128, 157, 130, 127))
        self.daily = self._tree("当務内訳", ("勤務日", "職員", "勤務記号", "時間外（分）", "夜間手当（分）",
                                           "出動・業務区間", "勤務実績", "出動・日誌の参照"),
                                (100, 130, 100, 100, 120, 300, 130, 300))
        self.review = self._tree("要確認", ("日付", "職員", "確認する内容", "原本・日誌の参照"), (105, 140, 550, 250))
        root.bind("<Control-Return>", lambda _: self.refresh())
        root.bind("<Control-s>", lambda _: self.save())

    def _tree(self, title, headings, widths):
        panel = ttk.Frame(self.tabs)
        self.tabs.add(panel, text=title)
        panel.rowconfigure(0, weight=1)
        panel.columnconfigure(0, weight=1)
        tree = ttk.Treeview(panel, columns=tuple(range(len(headings))), show="headings", selectmode="browse")
        for i, (heading, width) in enumerate(zip(headings, widths)):
            tree.heading(i, text=heading, anchor="w")
            tree.column(i, width=width, minwidth=width - 10, stretch=i == len(headings) - 1)
        tree.grid(row=0, column=0, sticky="nsew")
        vert = ttk.Scrollbar(panel, orient="vertical", command=tree.yview)
        vert.grid(row=0, column=1, sticky="ns")
        horiz = ttk.Scrollbar(panel, orient="horizontal", command=tree.xview)
        horiz.grid(row=1, column=0, sticky="ew")
        tree.configure(yscrollcommand=vert.set, xscrollcommand=horiz.set)
        tree.tag_configure("even", background="#F4F8F8")
        return tree

    def _show_files(self):
        for i, path in enumerate(self.paths):
            name = Path(path).name if path else "未選択"
            self.files[i].set(name if len(name) < 65 else name[:46] + "…" + name[-15:])
            if i < 2:
                self.file_buttons[i].configure(text="変更…" if path else "ファイルを選ぶ")
        if self.paths[2]:
            self.log_button.configure(text=self.files[2].get() + " を変更")
            self.clear_log.grid()
        else:
            self.log_button.configure(text="勤務日誌を追加（任意）")
            self.clear_log.grid_remove()
        if self.paths[1]:
            self.clear_dispatch.grid()
        else:
            self.clear_dispatch.grid_remove()
        self.refresh_button.configure(state="normal" if self._can_refresh() and not self.busy else "disabled")

    def _can_refresh(self):
        return bool(self.paths[0] and (self.paths[1] or self.paths[2] or self.settings.get("journal_folder")))

    def open_journal(self):
        if self.journal_window is not None and self.journal_window.root.winfo_exists():
            self.journal_window.root.lift()
            return
        if not self.paths[0]:
            self.choose(0)
            if not self.paths[0]:
                return
        self.journal_window = JournalWindow(self)

    def choose(self, index):
        if self.busy:
            return
        prior = self.paths[index] or next((path for path in self.paths if path), "")
        initialdir = str(Path(prior).parent) if prior and Path(prior).parent.is_dir() else ""
        file = filedialog.askopenfilename(
            parent=self.root, initialdir=initialdir,
            title=("勤務表・勤務実績を選ぶ", "夜間出動を選ぶ", "勤務日誌JSONを選ぶ")[index],
            filetypes=[("勤務日誌 JSON", "*.json")] if index == 2 else FILE_TYPES,
        )
        if file:
            self.paths[index] = file
            self.inputs = None
            self._show_files()
            self.settings.update(dict(zip(("roster", "dispatch", "log"), self.paths)))
            self._remember()
            self.refresh()

    def remove_input(self, index):
        if not self.busy:
            self.paths[index] = ""
            self.settings[("roster", "dispatch", "log")[index]] = ""
            self._remember()
            self._show_files()
            self.refresh()

    def refresh(self):
        if self.busy:
            return
        if not self._can_refresh():
            self.current = self.inputs = None
            self._clear_results()
            self.period.set("")
            self.month_select.configure(values=(), state="disabled")
            self.save_button.configure(state="disabled")
            return
        previous_month = self.current.month if self.current else self.settings.get("month")
        self.busy = True
        self.current = self.inputs = None
        self.status.set("Excelを読み込んでいます…")
        self.month_select.configure(state="disabled")
        self.refresh_button.configure(state="disabled")
        self.save_button.configure(state="disabled")
        for button in self.file_buttons:
            button.configure(state="disabled")
        self._clear_results()

        def worker(paths, folder):
            try:
                self.pending.put((load_inputs(*paths, journal_folder=folder), ""))
            except WorkbookError as exc:
                self.pending.put((None, str(exc)))
            except Exception:
                self.pending.put((None, "入力を読み込めませんでした。Excelを保存し、対象の2ファイルを確認してください。"))

        threading.Thread(target=worker, args=(tuple(self.paths), self.settings.get("journal_folder")), daemon=True).start()
        self.root.after(55, self._read_result, previous_month)

    def _read_result(self, previous_month):
        try:
            self.inputs, error = self.pending.get_nowait()
        except queue.Empty:
            self.root.after(55, self._read_result, previous_month)
            return
        self.busy = False
        for button in self.file_buttons:
            button.configure(state="normal")
        self._show_files()
        if error:
            self.period.set("")
            self.status.set(error)
            return
        options = [_month_text(month) for month in self.inputs.months]
        self.month_select.configure(values=options, state="readonly")
        month = previous_month if previous_month in self.inputs.months else self.inputs.suggested_month
        self.month_select.current(self.inputs.months.index(month))
        self.show_month()

    def _clear_results(self):
        for tree in (self.summary, self.daily, self.review):
            tree.delete(*tree.get_children())
        self.tabs.tab(2, text="要確認")

    def show_month(self):
        if self.inputs is None or self.month_select.current() < 0:
            return
        month = self.inputs.months[self.month_select.current()]
        self._clear_results()
        self.current = calculate_month(self.inputs, month)
        details = [(r[0], r[1], r[2], r[3], r[7], r[9], r[10], r[11]) for r in daily_rows(self.current)]
        for tree, rows in (
            (self.summary, summary_rows(self.current)), (self.daily, details), (self.review, review_rows(self.current)),
        ):
            for i, row in enumerate(rows):
                tree.insert("", "end", values=row, tags=("even",) if i % 2 else ())
        count = len(self.current.review)
        self.tabs.tab(2, text=f"要確認 {count}件")
        coverage = self.current.dispatch_coverage
        if coverage:
            seen = f"出動Excel {coverage[0]:%m/%d}〜{coverage[-1]:%m/%d}"
        elif self.inputs.dispatch.source_hash:
            seen = "出動Excelに対象月の記録なし"
        else:
            seen = "保存済み日誌を使用"
        self.status.set(f"{seen}　｜　照合用・支給確定前")
        self.save_button.configure(state="normal")
        self.settings.update(dict(zip(("roster", "dispatch", "log"), self.paths)), month=month)
        self._remember()

    def _remember(self):
        temporary = None
        try:
            self.settings_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                dir=self.settings_path.parent, mode="w", encoding="utf-8", delete=False,
            ) as handle:
                temporary = Path(handle.name)
                json.dump(self.settings, handle, ensure_ascii=False)
            temporary.replace(self.settings_path)
        except OSError:
            self.status.set(self.status.get() + "　ファイルの選択は次回に引き継がれません。")
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def save(self):
        if self.current is None:
            return
        folder = self.settings.get("output", "")
        destination = filedialog.asksaveasfilename(
            parent=self.root, title="取扱いが許可されたローカルフォルダへ保存",
            initialdir=folder if folder and Path(folder).is_dir() else "",
            initialfile=f"CIVIQ_{self.current.month}_照合用.xlsx",
            defaultextension=".xlsx", filetypes=[("照合用 Excel", "*.xlsx")],
        )
        if not destination:
            return
        try:
            saved = save_review(self.current, destination, self.paths)
        except WorkbookError as exc:
            self.status.set(str(exc))
            return
        self.status.set(f"{saved.name} を保存しました。")
        self.settings["output"] = str(saved.parent)
        self._remember()


def main():
    root = tk.Tk()
    AttendanceWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()
