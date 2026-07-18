"""Small Tk GUI for users who prefer file pickers over a terminal."""

from __future__ import annotations

import multiprocessing as mp
import queue
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from pathlib import Path

from .converter import (
    ConversionOptions,
    ConversionReport,
    convert_3mf_to_step,
    split_output_directory,
)


def _conversion_worker(
    input_path: str,
    output_path: str,
    options: ConversionOptions,
    events,
) -> None:
    """Run OpenCascade outside the GUI process so its memory dies with it."""
    try:
        report = convert_3mf_to_step(
            input_path,
            output_path,
            options,
            progress=lambda message: events.put(("progress", message)),
        )
        events.put(("done", report))
    except BaseException as exc:
        events.put(("error", f"{type(exc).__name__}: {exc}"))


class ConverterApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("3MF 转 STEP")
        self.root.minsize(620, 360)
        self.process_context = mp.get_context("spawn")
        self.events = None
        self.worker_process: mp.Process | None = None
        self.running = False

        self.input_var = tk.StringVar()
        self.output_var = tk.StringVar()
        self.tolerance_var = tk.StringVar(value="0.001")
        self.sew_var = tk.BooleanVar(value=True)
        self.solid_var = tk.BooleanVar(value=True)
        self.split_var = tk.BooleanVar(value=False)
        self.optimize_var = tk.BooleanVar(value=True)
        self.decimate_var = tk.BooleanVar(value=True)
        self.triangle_budget_var = tk.StringVar(value="100000")
        self.status_var = tk.StringVar(value="请选择一个 3MF 文件")
        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(100, self._drain_events)

    def _build(self) -> None:
        frame = ttk.Frame(self.root, padding=18)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(1, weight=1)

        ttk.Label(frame, text="输入 3MF").grid(row=0, column=0, sticky="w", pady=6)
        ttk.Entry(frame, textvariable=self.input_var).grid(row=0, column=1, sticky="ew", padx=8)
        ttk.Button(frame, text="选择…", command=self._choose_input).grid(row=0, column=2)

        ttk.Label(frame, text="输出 STEP").grid(row=1, column=0, sticky="w", pady=6)
        ttk.Entry(frame, textvariable=self.output_var).grid(row=1, column=1, sticky="ew", padx=8)
        ttk.Button(frame, text="选择…", command=self._choose_output).grid(row=1, column=2)

        options = ttk.LabelFrame(frame, text="转换选项", padding=12)
        options.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(14, 10))
        ttk.Checkbutton(options, text="缝合相邻三角面", variable=self.sew_var).grid(row=0, column=0, sticky="w")
        ttk.Checkbutton(options, text="闭合壳体生成实体", variable=self.solid_var).grid(row=0, column=1, sticky="w", padx=18)
        ttk.Checkbutton(
            options,
            text="合并共面三角面（减小 STEP）",
            variable=self.optimize_var,
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(10, 0))
        ttk.Checkbutton(
            options,
            text="高面数自动减面（保持拓扑）",
            variable=self.decimate_var,
        ).grid(row=2, column=0, sticky="w", pady=(10, 0))
        budget = ttk.Frame(options)
        budget.grid(row=2, column=1, sticky="w", padx=18, pady=(10, 0))
        ttk.Label(budget, text="总面数上限").pack(side="left")
        ttk.Entry(budget, textvariable=self.triangle_budget_var, width=10).pack(side="left", padx=(6, 0))
        ttk.Checkbutton(
            options,
            text="按 Build 项拆分多个 STEP",
            variable=self.split_var,
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(10, 0))
        ttk.Label(options, text="公差 (mm)").grid(row=4, column=0, sticky="w", pady=(10, 0))
        ttk.Entry(options, textvariable=self.tolerance_var, width=12).grid(row=4, column=1, sticky="w", padx=18, pady=(10, 0))
        ttk.Label(
            options,
            text="提示：大型多对象模型使用拆分输出可显著降低峰值内存。",
            foreground="#888888",
        ).grid(row=5, column=0, columnspan=2, sticky="w", pady=(10, 0))

        self.progress = ttk.Progressbar(frame, mode="indeterminate")
        self.progress.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(12, 6))
        ttk.Label(frame, textvariable=self.status_var, wraplength=570).grid(row=4, column=0, columnspan=3, sticky="w")
        actions = ttk.Frame(frame)
        actions.grid(row=5, column=0, columnspan=3, pady=(18, 0))
        self.convert_button = ttk.Button(actions, text="开始转换", command=self._start)
        self.convert_button.pack(side="left", padx=5)
        self.cancel_button = ttk.Button(
            actions,
            text="取消",
            command=self._cancel,
            state="disabled",
        )
        self.cancel_button.pack(side="left", padx=5)

    def _choose_input(self) -> None:
        value = filedialog.askopenfilename(filetypes=[("3MF 文件", "*.3mf"), ("所有文件", "*.*")])
        if value:
            self.input_var.set(value)
            self.output_var.set(str(Path(value).with_suffix(".step")))

    def _choose_output(self) -> None:
        value = filedialog.asksaveasfilename(
            defaultextension=".step",
            filetypes=[("STEP 文件", "*.step"), ("STP 文件", "*.stp")],
        )
        if value:
            self.output_var.set(value)

    def _start(self) -> None:
        try:
            tolerance = float(self.tolerance_var.get())
            triangle_budget = (
                int(self.triangle_budget_var.get())
                if self.decimate_var.get()
                else 0
            )
            options = ConversionOptions(
                sew=self.sew_var.get(),
                make_solids=self.solid_var.get(),
                tolerance_mm=tolerance,
                split_build_items=self.split_var.get(),
                merge_coplanar_faces=self.optimize_var.get(),
                triangle_budget=triangle_budget,
            )
            options.validate()
        except ValueError as exc:
            messagebox.showerror("选项错误", str(exc))
            return
        input_path = self.input_var.get().strip()
        output_path = self.output_var.get().strip()
        if not input_path or not output_path:
            messagebox.showerror("缺少文件", "请选择输入和输出文件。")
            return
        actual_output = (
            split_output_directory(output_path)
            if options.split_build_items
            else Path(output_path)
        )
        if actual_output.exists() and not messagebox.askyesno(
            "覆盖文件",
            f"输出位置已经存在，是否继续并覆盖同名 STEP？\n\n{actual_output}",
        ):
            return
        self.convert_button.configure(state="disabled")
        self.cancel_button.configure(state="normal")
        self.progress.start(12)
        self.status_var.set("准备转换…")
        self.events = self.process_context.Queue()
        self.worker_process = self.process_context.Process(
            target=_conversion_worker,
            args=(input_path, output_path, options, self.events),
            daemon=False,
        )
        self.running = True
        self.worker_process.start()

    def _drain_events(self) -> None:
        try:
            while self.events is not None:
                event, payload = self.events.get_nowait()
                if event == "progress":
                    self.status_var.set(str(payload))
                elif event == "done":
                    report = payload
                    assert isinstance(report, ConversionReport)
                    self._finish()
                    self.status_var.set(f"转换完成：{report.output_path}")
                    messagebox.showinfo(
                        "转换完成",
                        f"已生成：\n{report.output_path}\n\n"
                        f"STEP 文件：{len(report.output_paths)}\n"
                        f"Build 项：{report.build_items}\n"
                        f"实例：{report.mesh_instances}\n"
                        f"原始三角面：{report.input_triangles}\n"
                        f"转换三角面：{report.written_faces}\n"
                        f"闭合实体：{report.closed_solids}\n"
                        f"跳过退化面：{report.skipped_degenerate_triangles}",
                    )
                elif event == "error":
                    self._finish()
                    self.status_var.set(f"转换失败：{payload}")
                    messagebox.showerror("转换失败", str(payload))
        except (queue.Empty, EOFError, OSError):
            pass
        if (
            self.running
            and self.worker_process is not None
            and self.worker_process.exitcode is not None
        ):
            # Give a just-flushed Queue message one more UI cycle to arrive.
            self.root.after(100, self._check_unreported_exit)
        self.root.after(100, self._drain_events)

    def _check_unreported_exit(self) -> None:
        if (
            self.running
            and self.worker_process is not None
            and self.worker_process.exitcode is not None
        ):
            exit_code = self.worker_process.exitcode
            self._finish()
            self.status_var.set(f"转换进程异常结束（代码 {exit_code}）")
            messagebox.showerror(
                "转换进程异常结束",
                f"转换进程退出代码：{exit_code}\n可能是内存不足或底层 CAD 库异常。",
            )

    def _cancel(self, show_message: bool = True) -> None:
        if self.worker_process is not None and self.worker_process.is_alive():
            self.worker_process.terminate()
            self.worker_process.join(timeout=2)
        self._finish()
        self.status_var.set("转换已取消，内存已回收")
        if show_message:
            messagebox.showinfo("已取消", "转换进程已停止，CAD 中间数据已释放。")

    def _finish(self) -> None:
        self.progress.stop()
        self.convert_button.configure(state="normal")
        self.cancel_button.configure(state="disabled")
        self.running = False
        if self.worker_process is not None:
            self.worker_process.join(timeout=0.2)
        self.worker_process = None
        if self.events is not None:
            self.events.close()
            self.events = None

    def _on_close(self) -> None:
        if self.running and not messagebox.askyesno(
            "转换仍在进行",
            "关闭窗口会立即停止转换，是否继续？",
        ):
            return
        if self.running:
            self._cancel(show_message=False)
        self.root.destroy()


def main() -> None:
    mp.freeze_support()
    root = tk.Tk()
    try:
        ttk.Style().theme_use("aqua")
    except tk.TclError:
        pass
    ConverterApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
