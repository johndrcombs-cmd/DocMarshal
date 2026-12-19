"""Shared desktop interactions for the workspaces."""
from __future__ import annotations

from pathlib import Path
import re
import tkinter as tk
from tkinter import ttk, messagebox

import fitz
from PIL import Image, ImageTk


def sort_key(text):
    return tuple((0, int(part)) if part.isdigit() else (1, part.casefold())
                 for part in re.split(r"(\d+)", str(text)))


def sortable(table):
    headings = {column: table.heading(column, "text") for column in table["columns"]}
    def reorder(column, reverse):
        rows = table.get_children()
        for i, row in enumerate(sorted(rows, key=lambda key: sort_key(table.set(key, column)), reverse=reverse)):
            table.move(row, "", i)
        for key, label in headings.items():
            table.heading(key, text=label + (("  ↓" if reverse else "  ↑") if key == column else ""),
                          command=lambda k=key: reorder(k, k == column and not reverse))
        if table.selection():
            table.see(table.selection()[0])
    for key in headings:
        table.heading(key, command=lambda k=key: reorder(k, False))


def tooltip(widget, message, palette):
    timer = tip = None
    def hide(_event=None):
        nonlocal timer, tip
        if timer:
            widget.after_cancel(timer)
            timer = None
        if tip:
            tip.destroy()
            tip = None
    def show():
        nonlocal tip, timer
        timer = None
        if not widget.winfo_viewable():
            return
        tip = tk.Toplevel(widget)
        tip.overrideredirect(True)
        tk.Label(tip, text=message, background=palette["selected"], foreground=palette["text"],
                 wraplength=260, padx=12, pady=8, justify="left").pack()
        tip.update_idletasks()
        x = max(0, min(widget.winfo_rootx(), widget.winfo_screenwidth()-tip.winfo_reqwidth()-12))
        y = widget.winfo_rooty()+widget.winfo_height()+4
        if y + tip.winfo_reqheight() > widget.winfo_screenheight()-50:
            y = widget.winfo_rooty()-tip.winfo_reqheight()-4
        tip.geometry(f"+{x}+{y}")
    def enter(_event):
        nonlocal timer
        hide()
        timer = widget.after(650, show)
    widget.bind("<Enter>", enter, add="+")
    for event in ("<Leave>", "<ButtonPress>", "<Destroy>", "<Unmap>"):
        widget.bind(event, hide, add="+")


class DesktopExperience:
    def _install_experience(self):
        self.recent_documents = []
        for table in (self.database_table, self.tools_table, self.tool_history_table,
                      self.training_employee_table, self.employee_training_table):
            sortable(table)
        for widget, text in (
            (self.approve_button, "Check the destination first. Ctrl+Enter approves the selected document."),
            (self.import_button, "Choose one or more PDFs to copy into Incoming. Your originals stay in place."),
            (self.open_destination_button, "Show this file's destination in Explorer."),
            (self.scan_button, "Refresh the queue after adding PDFs to Incoming."),
            (self.select_all_button, "Select only the documents that match this search and filter."),
            (self.sort_search_entry, "Search by filename, unit, tool or document type. Ctrl+F"),
            (self.binder_document_box, "Choose another PDF in this category.")):
            tooltip(widget, text, self.theme)
        if not self.prefs["fleet_enabled"]:
            self.fleet_binder_button.pack_forget()
            self.database_fleet_view_button.pack_forget()
            self._show_database_view("tools")
            self._set_binder_mode("tools")
        if not self.prefs["tools_enabled"]:
            self.tool_binder_button.pack_forget()
            self.database_tools_view_button.pack_forget()
        self.drag_available = False
        try:
            from tkinterdnd2 import TkinterDnD, DND_FILES
            TkinterDnD._require(self.root)
            for widget in (self.sort_page_canvas, self.table):
                widget.drop_target_register(DND_FILES)
                widget.dnd_bind("<<Drop>>", self._drop_pdfs)
            self.drag_available = True
        except (ImportError, RuntimeError, tk.TclError, AttributeError):
            pass

    def _drop_pdfs(self, event):
        paths = self.root.tk.splitlist(event.data)
        if not paths or self._busy() or self.navigation.select() != str(self.sort_tab):
            return "refuse_drop"
        if not all(Path(p).suffix.lower() == ".pdf" and Path(p).is_file() for p in paths):
            self.status_var.set("Drop PDF files only. Folders and other file types were skipped.")
            return "refuse_drop"
        self._begin_import(paths)
        return "copy"

    def _record_recent(self):
        if not getattr(self, "active_binder_pdf", None) or not hasattr(self, "recent_documents"):
            return
        doc = (self.binder_mode, self._binder_selected_identity, self.active_binder_section, self.active_binder_pdf)
        self.recent_documents = [doc] + [r for r in self.recent_documents if r != doc][:11]

    def _open_recent(self, record):
        mode, identity, section, path = record
        self.binder_filter_var.set("")
        self._set_binder_mode(mode)
        for idx, binder in enumerate(self.binder_records):
            if self._binder_identity(binder) == identity and binder["available"]:
                self._activate_binder(idx)
                self._open_binder_section(section)
                if self.binder_document_paths.get(path.name) == path and path.is_file():
                    self.binder_document_var.set(path.name)
                    self._select_binder_document()
                    return
                break
        self._clear_binder_document()
        self.binder_page_status_var.set("That document is no longer in the binder.")

    def _gallery(self, recent=False):
        items = list(self.recent_documents) if recent else [
            (self.binder_mode, self._binder_selected_identity, self.active_binder_section, path)
            for path in self.binder_document_paths.values()]
        if not items:
            messagebox.showinfo("Virtual Binder", "Open a PDF to start your recent list." if recent else
                                "Choose a binder and a category containing PDFs.", parent=self.root)
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("Recently opened" if recent else "Documents in this category")
        dialog.transient(self.root)
        grid = ttk.Frame(dialog, padding=12)
        grid.pack(fill="both", expand=True)
        nav = ttk.Frame(dialog, padding=12)
        nav.pack(fill="x")
        def select(item):
            dialog.destroy()
            self._open_recent(item)
        def draw(offset):
            for widget in grid.winfo_children() + nav.winfo_children():
                widget.destroy()
            for idx, entry in enumerate(items[offset:offset+6]):
                path = entry[-1]
                tile = ttk.Button(grid, text=path.name if len(path.name) < 26 else path.name[:21]+"…pdf",
                                  width=24, compound="top", command=lambda obj=entry: select(obj),
                                  style="PolishUtility.TButton")
                tile.grid(row=idx//3, column=idx%3, padx=5, pady=5)
                tooltip(tile, path.name, self.theme)
                try:
                    with fitz.open(path) as pdf:
                        page = pdf[0]
                        scale = min(128 / max(1, page.rect.width), 148 / max(1, page.rect.height))
                        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB)
                        tile.thumb = ImageTk.PhotoImage(Image.frombytes("RGB", (pix.width, pix.height), pix.samples), master=tile)
                        tile.configure(image=tile.thumb)
                except (OSError, ValueError, RuntimeError, IndexError):
                    tile.configure(text="Unavailable\n" + path.name[:18], state="disabled")
            ttk.Button(nav, text="Previous", command=lambda: draw(offset-6),
                       state="normal" if offset else "disabled").pack(side="left")
            ttk.Button(nav, text="Next", command=lambda: draw(offset+6),
                       state="normal" if offset+6 < len(items) else "disabled").pack(side="right")
            ttk.Label(nav, text=f"{offset+1} – {min(offset+6, len(items))} of {len(items)}").pack()
        draw(0)
        dialog.grab_set()
        dialog.bind("<Escape>", lambda _: dialog.destroy())
