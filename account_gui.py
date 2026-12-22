"""多帳號 CloudOP 登入介面。"""
import threading
import tkinter as tk
from tkinter import messagebox, ttk, simpledialog
import json
import re
import time
import subprocess
import os
import update_check
import enterFirstDoc
import script_engine

import cloudop_login
from app_paths import RESOURCE_DIR
from credential_store import load_accounts, migrate_plaintext, save_accounts


BUILTIN_SCRIPTS = ("公告週知_要輸入pin", "公告週知", "送歸存檔_要輸入pin", "送歸存檔", "自動會辦_要輸入pin", "自動會辦")


class App:
    def __init__(self, root):
        self.root = root
        self.root.title(f"公文小幫手 v{update_check.VERSION}：帳號登入")
        self.root.iconbitmap(str(RESOURCE_DIR / "assets" / "docpilot.ico"))
        self.root.resizable(False, False)
        self.driver = None
        self.pin_entered = tk.BooleanVar(value=False)
        self.busy = False
        self.record_state = "idle"
        self.record_toggle = threading.Event()
        self.accounts = load_accounts()
        imported = migrate_plaintext()
        self.accounts = load_accounts()
        frame = ttk.Frame(root, padding=16)
        frame.grid()
        ttk.Label(frame, text="選擇帳號").grid(row=0, column=0, sticky="w")
        self.choice = ttk.Combobox(frame, width=29, state="readonly")
        self.choice.grid(row=0, column=1, columnspan=2, padx=8)
        self.choice.bind("<<ComboboxSelected>>", self.select_account)
        ttk.Label(frame, text="帳號").grid(row=1, column=0, sticky="w", pady=8)
        self.account = ttk.Entry(frame, width=32)
        self.account.grid(row=1, column=1, columnspan=2, padx=8)
        ttk.Label(frame, text="密碼").grid(row=2, column=0, sticky="w")
        self.password = ttk.Entry(frame, width=32, show="*")
        self.password.grid(row=2, column=1, columnspan=2, padx=8)
        self.save_button = ttk.Button(frame, text="新增／更新", command=self.save)
        self.save_button.grid(row=3, column=0, pady=12)
        self.delete_button = ttk.Button(frame, text="刪除", command=self.delete)
        self.delete_button.grid(row=3, column=1)
        self.login_button = ttk.Button(frame, text="登入", command=self.login)
        self.login_button.grid(row=3, column=2)
        ttk.Button(frame, text="查看已儲存帳號與密碼", command=self.show_saved_credentials).grid(
            row=4, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        self.status = tk.StringVar(value=f"已匯入 {imported} 組帳密，請選擇帳號。" if imported else "請選擇帳號。")
        ttk.Label(frame, textvariable=self.status, wraplength=340).grid(row=5, column=0, columnspan=3, sticky="w")
        actions = ttk.LabelFrame(frame, text="公文操作", padding=8)
        actions.grid(row=6, column=0, columnspan=3, sticky="ew", pady=8)
        self.counts = {}
        self.action_buttons = []
        for row, (label, method) in enumerate([
            ("點選主辦公文", self.main_docs), ("點選第一則主辦公文", self.first_doc),
            ("公告週知", self.run_named), ("送歸存檔", self.run_named),
            ("點選會辦公文", self.countersign_docs), ("點選第一則會辦公文", self.first_doc),
            ("自動會辦", self.run_named)]):
            row = row if row <= 2 else row + 2
            button = ttk.Button(actions, text=label)
            button.grid(row=row, column=0, sticky="ew", pady=2)
            self.action_buttons.append(button)
            if method == self.run_named:
                button.configure(command=self.named_command(label))
                count = ttk.Entry(actions, width=6)
                count.insert(0, "1")
                count.grid(row=row, column=1, padx=5)
                ttk.Label(actions, text="次").grid(row=row, column=2)
                self.counts[label] = count
            else:
                button.configure(command=method)
        ttk.Label(actions, text="公告週知內容").grid(row=3, column=0, sticky="w", pady=(8, 2))
        self.announcement_text = ttk.Entry(actions, width=28)
        self.announcement_text.insert(0, "擬公告週知。")
        self.announcement_text.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(0, 5))
        self.pin_checkbox = ttk.Checkbutton(actions, text="已輸入 PIN", variable=self.pin_entered)
        self.pin_checkbox.grid(row=9, column=0, sticky="w", pady=2)
        ttk.Button(actions, text="腳本編輯／錄製", command=self.open_editor).grid(row=10, column=0, sticky="ew", pady=5)
        self.editor = None
        self.record_stop = threading.Event()
        self.refresh()
        self.update_buttons()
        root.update_idletasks()
        root.geometry(f"+{max(0, root.winfo_screenwidth() - root.winfo_width())}+0")
        root.protocol("WM_DELETE_WINDOW", self.close)
        threading.Thread(target=self.check_updates, daemon=True).start()

    def check_updates(self):
        try:
            latest = update_check.latest_version()
            if latest:
                self.root.after(0, self.show_update, latest)
        except Exception:
            # Network failures must never prevent startup or interrupt the user.
            pass

    def show_update(self, latest):
        if messagebox.askyesno("發現新版本", f"目前版本：{update_check.VERSION}\n最新版本：{latest['tag']}\n\n是否下載並安裝？安裝前會關閉程式。", parent=self.root):
            self.status.set("正在下載更新，請稍候…")
            threading.Thread(target=self.download_update, args=(latest,), daemon=True).start()

    def download_update(self, latest):
        try:
            installer = update_check.download_update(latest)
        except Exception as exc:
            self.root.after(0, self.update_failed, str(exc))
            return
        self.root.after(0, self.install_update, installer)

    def update_failed(self, error):
        self.status.set("更新下載失敗。")
        messagebox.showerror("更新失敗", error, parent=self.root)

    def install_update(self, installer):
        if self.busy:
            self.status.set("更新已下載；請完成目前工作後重新啟動程式更新。")
            return
        if self.editor and self.editor.winfo_exists() and not self.confirm_discard():
            self.status.set("已取消安裝更新。")
            return
        try:
            if self.driver:
                self.driver.quit()
                self.driver = None
            msiexec = os.path.join(os.environ["SystemRoot"], "System32", "msiexec.exe")
            subprocess.Popen([msiexec, "/i", str(installer), "/passive", "/norestart"])
        except Exception as exc:
            self.update_failed(str(exc))
            return
        self.root.destroy()

    def refresh(self, selected=""):
        self.choice["values"] = sorted(self.accounts)
        if selected in self.accounts:
            self.choice.set(selected)
            self.select_account()
        else:
            self.choice.set("")
            self.account.delete(0, tk.END)
            self.password.delete(0, tk.END)

    def select_account(self, event=None):
        name = self.choice.get()
        self.account.delete(0, tk.END)
        self.account.insert(0, name)
        self.password.delete(0, tk.END)

    def show_saved_credentials(self):
        name = self.choice.get()
        if name not in self.accounts:
            messagebox.showinfo("查看帳密", "請先選擇已儲存的帳號。", parent=self.root)
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("查看已儲存帳號與密碼")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        frame = ttk.Frame(dialog, padding=16)
        frame.grid(sticky="nsew")
        ttk.Label(frame, text="帳號").grid(row=0, column=0, sticky="w", pady=4)
        account = ttk.Entry(frame, width=32)
        account.insert(0, name)
        account.state(["readonly"])
        account.grid(row=0, column=1, sticky="ew", padx=(8, 0))
        ttk.Label(frame, text="密碼").grid(row=1, column=0, sticky="w", pady=4)
        password = ttk.Entry(frame, width=32, show="*")
        password.insert(0, self.accounts[name])
        password.state(["readonly"])
        password.grid(row=1, column=1, sticky="ew", padx=(8, 0))
        visible = tk.BooleanVar(master=dialog, value=False)
        ttk.Checkbutton(frame, text="顯示密碼", variable=visible,
                        command=lambda: password.configure(show="" if visible.get() else "*")).grid(
                            row=2, column=1, sticky="w", padx=(8, 0), pady=4)
        ttk.Button(frame, text="關閉", command=dialog.destroy).grid(row=3, column=1, sticky="e", pady=(8, 0))
        dialog.grab_set()

    def save(self):
        name, password = self.account.get().strip(), self.password.get()
        if not name or not password:
            messagebox.showerror("資料不足", "請輸入帳號和密碼。")
            return
        if any(ord(char) < 32 or ord(char) == 127 for char in password):
            messagebox.showerror("密碼格式錯誤", "密碼含有換行或其他控制字元，請重新輸入後儲存。")
            return
        original = self.choice.get()
        updated = dict(self.accounts)
        if original and original != name:
            updated.pop(original, None)
        updated[name] = password
        try:
            save_accounts(updated)
            self.accounts = load_accounts()
            self.refresh(name)
            self.status.set(f"已加密儲存帳號：{name}")
        except Exception as exc:
            messagebox.showerror("儲存失敗", str(exc))

    def delete(self):
        name = self.choice.get()
        if not name or not messagebox.askyesno("刪除帳號", f"確定刪除 {name}？"):
            return
        updated = dict(self.accounts)
        updated.pop(name)
        try:
            save_accounts(updated)
            self.accounts = load_accounts()
            self.refresh()
            self.status.set(f"已刪除帳號：{name}")
        except Exception as exc:
            messagebox.showerror("刪除失敗", str(exc))

    def login(self):
        name = self.choice.get()
        if self.busy or name not in self.accounts:
            self.status.set("請先選擇已儲存的帳號。")
            return
        if any(ord(char) < 32 or ord(char) == 127 for char in self.accounts[name]):
            self.status.set("已儲存的密碼含有換行或其他控制字元；請重新輸入密碼，按「新增／更新」後再登入。")
            return
        previous_driver = self.driver
        self.driver = None
        self.pin_entered.set(False)
        self.busy = True
        self.update_buttons()
        self.status.set(f"正在關閉原瀏覽器並登入 {name}，請稍候……" if previous_driver else f"正在登入 {name}，請稍候……")
        threading.Thread(target=self.login_worker, args=(name, self.accounts[name], previous_driver), daemon=True).start()

    def login_worker(self, name, password, previous_driver=None):
        try:
            if previous_driver is not None:
                try:
                    previous_driver.quit()
                except Exception as exc:
                    self.root.after(0, self.close_driver_failed, previous_driver, str(exc))
                    return
            driver = cloudop_login.login((name, password), allow_local_network=True)
            self.root.after(0, self.login_success, name, driver)
        except Exception as exc:
            self.root.after(0, self.login_failed, str(exc))

    def close_driver_failed(self, driver, error):
        self.driver = driver
        self.busy = False
        self.status.set(f"無法關閉原瀏覽器，未開始新登入：{error}")
        self.update_buttons()

    def login_success(self, name, driver):
        self.driver = driver
        self.busy = False
        self.status.set(f"{name} 已登入成功，Chrome 保持開啟。")
        self.update_buttons()

    def login_failed(self, error):
        self.busy = False
        self.update_buttons()
        self.status.set(f"登入失敗：{error}")

    def named_command(self, name):
        from functools import partial
        return partial(self.run_named, name)

    def work(self, label, operation):
        if self.busy:
            messagebox.showinfo("執行中", "請等待目前工作完成。")
            return
        if not self.driver:
            messagebox.showinfo("尚未登入", "請先登入。")
            return
        self.busy = True
        self.update_buttons()
        self.status.set(f"正在執行：{label}")
        def worker():
            try:
                operation()
                self.root.after(0, self.work_done, f"已完成：{label}")
            except Exception as exc:
                self.root.after(0, self.work_done, f"{label}失敗：{exc}")
        threading.Thread(target=worker, daemon=True).start()

    def work_done(self, message):
        self.busy = False
        self.record_state = "idle"
        self.update_buttons()
        if message != "已完成：錄製":
            self.status.set(message)
        if "失敗" in message:
            messagebox.showerror("執行失敗", message)

    def progress(self, cycle, number, step):
        name = step.get("name") or step["action"]
        self.root.after(0, self.status.set, f"第 {cycle} 次、第 {number} 行：{name}")

    def main_docs(self):
        self.work("主辦公文", lambda: script_engine.click_list(self.driver, "主辦公文"))

    def countersign_docs(self):
        self.work("會辦公文", lambda: script_engine.click_list(self.driver, "會辦公文"))

    def first_doc(self):
        self.work("第一則公文", lambda: enterFirstDoc.click_first_document(self.driver, timeout=15))

    def get_pin(self, content):
        if any(step.get("value") == "${PIN}" for _, step in script_engine.parse_script(content)):
            return simpledialog.askstring("PIN", "請輸入 PIN：", show="*", parent=self.root)
        return ""

    def run_content(self, label, content, count):
        try:
            pin = self.get_pin(content)
        except ValueError as exc:
            messagebox.showerror("腳本錯誤", str(exc))
            return
        if pin is None:
            return
        self.work(label, lambda: script_engine.run_script(self.driver, content, count, pin, progress=self.progress))

    def run_named(self, name):
        try:
            count = int(self.counts[name].get())
            if count < 1:
                raise ValueError("次數必須是大於零的整數。")
            use_first = not self.pin_entered.get()
            first = (script_engine.FOLDER / (name + "_要輸入pin.script")).read_text(encoding="utf-8-sig") if use_first else None
            remaining = count - (1 if use_first else 0)
            later = (script_engine.FOLDER / (name + ".script")).read_text(encoding="utf-8-sig") if remaining else None
            if name == "公告週知":
                text = self.announcement_text.get()
                if not text.strip():
                    raise ValueError("請輸入公告週知內容。")
                first = script_engine.set_announcement_text(first, text) if first is not None else None
                later = script_engine.set_announcement_text(later, text) if later is not None else None
            for content in (first, later):
                if content is not None:
                    script_engine.parse_script(content)
            pin = self.get_pin("\n".join(content for content in (first, later) if content is not None))
        except (OSError, ValueError) as exc:
            messagebox.showerror("無法執行", str(exc))
            return
        if pin is None:
            return
        def run_sequence():
            if first is not None:
                script_engine.run_script(self.driver, first, 1, pin, progress=self.progress)
                self.root.after(0, self.pin_entered.set, True)
            if later is not None:
                script_engine.run_script(self.driver, later, remaining, pin, progress=self.progress, start_cycle=2 if use_first else 1)
        self.work(name, run_sequence)

    def open_editor(self):
        if self.editor and self.editor.winfo_exists():
            self.editor.lift()
            return
        self.editor = tk.Toplevel(self.root)
        self.editor.title(f"腳本編輯／錄製 v{update_check.VERSION}")
        self.script_name = ttk.Combobox(self.editor, values=BUILTIN_SCRIPTS, state="readonly")
        self.script_name.set("公告週知_要輸入pin")
        self.script_name.pack(fill="x", padx=8, pady=5)
        self.script_name.bind("<<ComboboxSelected>>", self.change_script)
        self.loaded_name = self.script_name.get()
        self.saved_content = ""
        text_frame = ttk.Frame(self.editor)
        text_frame.pack(fill="both", expand=True, padx=8)
        self.line_numbers = tk.Canvas(text_frame, width=48, highlightthickness=0, background="#eeeeee")
        self.line_numbers.pack(side="left", fill="y")
        scrollbar = ttk.Scrollbar(text_frame, orient="vertical")
        scrollbar.pack(side="right", fill="y")
        self.script_text = tk.Text(text_frame, width=85, height=22, undo=True, wrap="none", yscrollcommand=self.text_scrolled)
        self.script_text.pack(side="left", fill="both", expand=True)
        scrollbar.configure(command=self.script_text.yview)
        horizontal = ttk.Scrollbar(self.editor, orient="horizontal", command=self.script_text.xview)
        horizontal.pack(fill="x", padx=8)
        self.script_text.configure(xscrollcommand=horizontal.set)
        self.script_text.bind("<<Modified>>", self.text_modified)
        self.script_text.bind("<Configure>", self.draw_lines)
        naming = ttk.Frame(self.editor)
        naming.pack(fill="x", padx=8, pady=5)
        ttk.Label(naming, text="所選步驟名稱").pack(side="left")
        self.step_name = ttk.Entry(naming)
        self.step_name.pack(side="left", fill="x", expand=True, padx=5)
        ttk.Button(naming, text="設定名稱", command=self.set_step_name).pack(side="left")
        self.script_text.bind("<ButtonRelease-1>", self.select_step)
        buttons = ttk.Frame(self.editor)
        buttons.pack(fill="x", padx=8, pady=8)
        self.editor_buttons = {}
        for label, command in [("新增腳本", self.new_script), ("刪除腳本", self.delete_script), ("載入", self.reload_script), ("儲存", self.save_script),
                               ("執行", self.run_editor), ("開始錄製", self.record_start),
                               ("暫停錄製", self.record_pause), ("停止錄製", self.record_end)]:
            button = ttk.Button(buttons, text=label, command=command)
            button.pack(side="left", padx=3)
            self.editor_buttons[label] = button
            if label == "執行":
                self.editor_count = ttk.Entry(buttons, width=5)
                self.editor_count.insert(0, "1")
                self.editor_count.pack(side="left", padx=(2, 0))
                ttk.Label(buttons, text="次").pack(side="left")
        self.editor.protocol("WM_DELETE_WINDOW", self.close_editor)
        self.refresh_scripts()
        self.load_script()
        self.update_buttons()
        self.editor.after_idle(self.draw_lines)

    def update_buttons(self):
        def enabled(widget, value):
            widget.state(["!disabled" if value else "disabled"])
        enabled(self.login_button, not self.busy)
        for widget in (self.save_button, self.delete_button, self.account, self.password, self.choice):
            enabled(widget, not self.busy)
        for button in self.action_buttons:
            enabled(button, not self.busy and self.driver is not None)
        enabled(self.pin_checkbox, not self.busy and self.driver is not None)
        if self.editor and self.editor.winfo_exists():
            for label in ("新增腳本", "載入", "儲存"):
                enabled(self.editor_buttons[label], not self.busy)
            enabled(self.editor_buttons["刪除腳本"], not self.busy and self.loaded_name.casefold() not in {n.casefold() for n in BUILTIN_SCRIPTS})
            enabled(self.editor_buttons["執行"], not self.busy and self.driver is not None)
            enabled(self.editor_buttons["開始錄製"], not self.busy and self.driver is not None)
            enabled(self.editor_buttons["暫停錄製"], self.record_state in ("recording", "paused"))
            enabled(self.editor_buttons["停止錄製"], self.record_state in ("recording", "paused"))
            self.editor_buttons["暫停錄製"].configure(text="繼續錄製" if self.record_state == "paused" else "暫停錄製")
            self.script_name.state(["disabled" if self.busy else "!disabled", "readonly"])

    def text_scrolled(self, first, last):
        if hasattr(self, "script_text"):
            self.script_text.after_idle(self.draw_lines)
        if hasattr(self, "editor") and self.editor and self.editor.winfo_exists():
            for widget in self.script_text.master.winfo_children():
                if isinstance(widget, ttk.Scrollbar):
                    widget.set(first, last)

    def text_modified(self, event=None):
        if self.script_text.edit_modified():
            self.script_text.edit_modified(False)
            self.draw_lines()

    def draw_lines(self, event=None):
        if not self.editor or not self.editor.winfo_exists():
            return
        canvas = self.line_numbers
        canvas.delete("all")
        index = self.script_text.index("@0,0")
        while True:
            info = self.script_text.dlineinfo(index)
            if not info:
                break
            canvas.create_text(42, info[1], anchor="ne", text=index.split(".")[0], fill="#666666", font=self.script_text.cget("font"))
            next_index = self.script_text.index(index + "+1line")
            if next_index == index:
                break
            index = next_index

    def select_step(self, event=None):
        line = self.script_text.index("insert").split(".")[0]
        try:
            step = json.loads(self.script_text.get(line + ".0", line + ".end"))
            name = step.get("name", "") if isinstance(step, dict) else ""
        except (ValueError, TypeError):
            name = ""
        self.step_name.delete(0, tk.END)
        self.step_name.insert(0, name)

    def set_step_name(self):
        line = self.script_text.index("insert").split(".")[0]
        try:
            step = json.loads(self.script_text.get(line + ".0", line + ".end"))
            if not isinstance(step, dict) or "action" not in step:
                raise ValueError("請先在文字框選取一行有效的步驟。")
            step["name"] = self.step_name.get().strip()
        except (ValueError, TypeError) as exc:
            messagebox.showerror("無法設定名稱", str(exc), parent=self.editor)
            return
        self.script_text.delete(line + ".0", line + ".end")
        self.script_text.insert(line + ".0", json.dumps({"name": step.get("name", ""), **step}, ensure_ascii=False))
        self.script_text.mark_set("insert", line + ".0")

    def refresh_scripts(self):
        fixed = {name.casefold() for name in BUILTIN_SCRIPTS}
        custom = sorted((p.stem for p in script_engine.FOLDER.glob("*.script")
                         if p.is_file() and not p.is_symlink() and p.stem.casefold() not in fixed), key=str.casefold)
        self.script_name["values"] = list(BUILTIN_SCRIPTS) + custom

    def confirm_discard(self):
        if self.script_text.get("1.0", "end-1c") == self.saved_content:
            return True
        answer = messagebox.askyesnocancel("尚未儲存", f"{self.loaded_name} 有未儲存的修改，要先儲存嗎？", parent=self.editor)
        if answer is None:
            return False
        return self.save_script() if answer else True

    def change_script(self, event=None):
        selected = self.script_name.get()
        if selected == self.loaded_name:
            return
        if not self.confirm_discard():
            self.script_name.set(self.loaded_name)
            return
        previous = self.loaded_name
        self.loaded_name = selected
        if not self.load_script():
            self.loaded_name = previous
            self.script_name.set(previous)
        self.update_buttons()

    def reload_script(self):
        if self.confirm_discard():
            self.load_script()

    def load_script(self):
        path = script_engine.FOLDER / (self.loaded_name + ".script")
        try:
            content = path.read_text(encoding="utf-8-sig") if path.exists() else ""
        except (OSError, UnicodeError) as exc:
            messagebox.showerror("載入失敗", str(exc), parent=self.editor)
            return False
        lines = content.splitlines(keepends=True)
        self.script_text.delete("1.0", tk.END)
        for line in lines:
            try:
                step = json.loads(line)
                if isinstance(step, dict) and "action" in step:
                    ending = "\n" if line.endswith("\n") else ""
                    line = json.dumps({"name": step.get("name", ""), **step}, ensure_ascii=False) + ending
            except (ValueError, TypeError):
                pass
            self.script_text.insert(tk.END, line)
        self.saved_content = self.script_text.get("1.0", "end-1c")
        return True

    def save_script(self):
        path = script_engine.FOLDER / (self.loaded_name + ".script")
        try:
            content = self.script_text.get("1.0", "end-1c")
            path.write_text(content, encoding="utf-8")
        except OSError as exc:
            messagebox.showerror("儲存失敗", str(exc), parent=self.editor)
            return False
        self.saved_content = content
        self.status.set(f"已儲存 {path.name}")
        return True

    def new_script(self):
        name = simpledialog.askstring("新增腳本", "請輸入腳本名稱（不必加 .script）：", parent=self.editor)
        if name is None:
            return
        name = name.strip()
        if name.lower().endswith(".script"):
            name = name[:-7].strip()
        if (not name or name.endswith(".") or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
                or re.fullmatch(r'(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?', name)):
            messagebox.showerror("名稱無效", "請輸入有效的檔案名稱，不可包含路徑或 Windows 保留字。", parent=self.editor)
            return
        if name.casefold() in {n.casefold() for n in BUILTIN_SCRIPTS}:
            messagebox.showerror("名稱重複", "此名稱為固有腳本，請使用其他名稱。", parent=self.editor)
            return
        if not self.confirm_discard():
            return
        path = script_engine.FOLDER / (name + ".script")
        try:
            with path.open("x", encoding="utf-8"):
                pass
        except OSError as exc:
            messagebox.showerror("新增失敗", str(exc), parent=self.editor)
            return
        self.refresh_scripts()
        self.loaded_name = name
        self.script_name.set(name)
        self.load_script()
        self.update_buttons()
        self.status.set(f"已新增 {path.name}")

    def delete_script(self):
        name = self.loaded_name
        if name.casefold() in {n.casefold() for n in BUILTIN_SCRIPTS}:
            return
        path = script_engine.FOLDER / (name + ".script")
        if path.is_symlink() or not path.is_file():
            messagebox.showerror("刪除失敗", "找不到可刪除的腳本檔案。", parent=self.editor)
            return
        if not messagebox.askyesno("刪除腳本", f"確定刪除 {path.name}？未儲存的內容也會消失。", parent=self.editor):
            return
        try:
            path.unlink()
        except OSError as exc:
            messagebox.showerror("刪除失敗", str(exc), parent=self.editor)
            return
        self.loaded_name = BUILTIN_SCRIPTS[0]
        self.script_name.set(self.loaded_name)
        self.refresh_scripts()
        self.load_script()
        self.update_buttons()
        self.status.set(f"已刪除 {path.name}")

    def run_editor(self):
        try:
            count = int(self.editor_count.get())
            if count < 1:
                raise ValueError
        except ValueError:
            messagebox.showerror("無法執行", "次數必須是大於零的整數。", parent=self.editor)
            return
        self.run_content("編輯器腳本", self.script_text.get("1.0", "end-1c"), count)

    def record_start(self):
        self.record_stop.clear()
        self.record_toggle.clear()
        self.record_state = "starting"
        self.work("錄製", self.record_worker)

    def record_worker(self):
        identifier = script_engine.start_recording(self.driver)
        count = 0
        self.root.after(0, self.record_state_changed, "recording")
        try:
            while not self.record_stop.wait(0.2):
                if self.record_toggle.is_set():
                    self.record_toggle.clear()
                    if identifier is not None:
                        actions = script_engine.read_recording(self.driver)
                        if actions:
                            count += len(actions)
                            self.root.after(0, self.record_append, actions)
                        script_engine.stop_recording(self.driver, identifier)
                        identifier = None
                        self.root.after(0, self.record_state_changed, "paused")
                    else:
                        identifier = script_engine.start_recording(self.driver)
                        self.root.after(0, self.record_state_changed, "recording")
                if identifier is not None:
                    actions = script_engine.read_recording(self.driver)
                    if actions:
                        count += len(actions)
                        self.root.after(0, self.record_append, actions)
            if identifier is not None:
                actions = script_engine.read_recording(self.driver)
                if actions:
                    count += len(actions)
                    self.root.after(0, self.record_append, actions)
        finally:
            if identifier is not None:
                script_engine.stop_recording(self.driver, identifier)
        self.root.after(0, self.record_finished, count)

    def record_state_changed(self, state):
        if self.record_stop.is_set():
            return
        self.record_state = state
        self.status.set("錄製中。" if state == "recording" else "已暫停錄製；按繼續錄製後才會記錄動作。")
        self.update_buttons()

    def record_pause(self):
        self.record_state = "changing"
        self.record_toggle.set()
        self.update_buttons()
        self.status.set("正在切換錄製狀態……")

    def record_append(self, actions):
        if self.editor and self.editor.winfo_exists():
            at_bottom = self.script_text.yview()[1] >= 0.99
            content = self.script_text.get("1.0", "end-1c")
            if content and not content.endswith("\n"):
                self.script_text.insert("end-1c", "\n")
            for action in actions:
                action.setdefault("name", "")
                if action.get("xpath"):
                    action.setdefault("timeout", 15)
                self.script_text.insert("end-1c", json.dumps({"name": action.get("name", ""), **action}, ensure_ascii=False) + "\n")
            if at_bottom:
                self.script_text.see(tk.END)

    def record_finished(self, count):
        self.status.set(f"錄製完成，共 {count} 個步驟；請檢查後儲存。")

    def record_end(self):
        self.record_state = "stopping"
        self.record_stop.set()
        self.update_buttons()

    def close_editor(self):
        if self.busy:
            messagebox.showinfo("執行中", "請先停止錄製或等待腳本執行完成。")
            return
        if not self.confirm_discard():
            return
        self.editor.destroy()
        self.editor = None

    def close(self):
        if self.busy:
            messagebox.showinfo("登入中", "請等待登入結果後再關閉。")
            return
        if self.editor and self.editor.winfo_exists() and not self.confirm_discard():
            return
        if self.driver:
            self.driver.quit()
        self.root.destroy()


if __name__ == "__main__":
    window = tk.Tk()
    try:
        App(window)
        window.mainloop()
    except Exception as exc:
        messagebox.showerror("啟動失敗", str(exc))
        window.destroy()
