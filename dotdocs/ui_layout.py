from __future__ import annotations

from .preferences import training_site
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageDraw, ImageTk


PAGE_SUFFIXES = ("", "PG2", "PG3", "PG4", "PG5", "PG6", "PG7", "PG8", "PG9", "PG10")
FILTERS = ("Active", "All", "Ready", "Needs Review", "Approved", "Duplicates", "Not DOT", "Failed")


def button_role_visuals(theme: dict) -> dict[str, tuple[str, str, str, str]]:
    """Return normal, hover, pressed, and border colors for each action role."""
    return {
        "main": (theme["accent"], theme["accent_hover"], "#D68B08", theme["accent"]),
        "primary": (theme["selected"], theme["surface_hover"], theme["input"], theme["border_focus"]),
        "secondary": (theme["selected"], theme["surface_hover"], theme["input"], theme["border"]),
        "utility": (theme["surface"], theme["raised"], theme["input"], theme["border_quiet"]),
        "warning": (theme["selected"], theme["surface_hover"], theme["input"], theme["warning"]),
        "danger": (theme["selected"], theme["surface_hover"], theme["input"], theme["danger"]),
    }


def _rounded_rectangle(canvas, x1, y1, x2, y2, *, radius, **kwargs):
    radius = max(1, min(radius, (x2 - x1) / 2, (y2 - y1) / 2))
    points = (
        x1 + radius, y1, x2 - radius, y1, x2, y1, x2, y1 + radius,
        x2, y2 - radius, x2, y2, x2 - radius, y2, x1 + radius, y2,
        x1, y2, x1, y2 - radius, x1, y1 + radius, x1, y1,
    )
    return canvas.create_polygon(points, smooth=True, splinesteps=24, **kwargs)


def _rounded_style_image(root, color: str, *, radius: int, border: str | None = None, backdrop: str, size=(32, 32)):
    """Create a scalable rounded patch for a native ttk style element."""
    scale = min(1.45, max(1.0, float(root.tk.call("tk", "scaling")) * .75))
    width, height = (max(16, round(value * scale)) for value in size)
    image = Image.new("RGB", (width, height), backdrop)
    draw = ImageDraw.Draw(image)
    scaled_radius = radius
    draw.rounded_rectangle(
        (0, 0, width - 1, height - 1),
        radius=scaled_radius,
        fill=color,
        outline=border or color,
        width=max(1, round(scale)),
    )
    return ImageTk.PhotoImage(image, master=root)


def install_rounded_ttk_elements(root, style: ttk.Style, theme: dict) -> None:
    """Install image-backed rounded ttk elements while retaining native widget semantics."""
    images = []

    def image(color, *, radius=7, border=None, backdrop=None, size=(22, 22)):
        result = _rounded_style_image(
            root, color, radius=radius, border=border,
            backdrop=backdrop or theme["raised"], size=size,
        )
        images.append(result)
        return result

    role_prefixes = {
        "main": "PolishMain",
        "primary": "PolishPrimary",
        "secondary": "PolishSecondary",
        "utility": "PolishUtility",
        "warning": "PolishWarning",
        "danger": "PolishDanger",
    }
    role_colors = {
        role_prefixes[role]: colors for role, colors in button_role_visuals(theme).items()
    }
    role_colors.update({
        "Segment": (theme["navigation"], theme["surface_hover"], theme["input"], theme["navigation"]),
        "Selected.Segment": (theme["selected"], theme["selected"], theme["input"], theme["selected"]),
    })
    for prefix, (normal_color, hover_color, pressed_color, border_color) in role_colors.items():
        backdrop = theme["navigation"] if "Segment" in prefix else theme["raised"] if prefix == "PolishMain" else theme["surface"]
        normal = image(normal_color, border=border_color, backdrop=backdrop)
        hover = image(hover_color, border=theme["border_focus"] if prefix == "Segment" else hover_color, backdrop=backdrop)
        pressed = image(pressed_color, border=pressed_color, backdrop=backdrop)
        focus = image(normal_color, border=theme["border_focus"], backdrop=backdrop)
        disabled = image(theme["surface"], border=theme["border_quiet"], backdrop=backdrop)
        element = f"{prefix}.rounded"
        style.element_create(
            element,
            "image",
            normal,
            ("disabled", disabled),
            ("pressed", pressed),
            ("active", hover),
            ("focus", focus),
            border=7, padding=1,
            sticky="nsew",
        )
        style.layout(
            f"{prefix}.TButton",
            [(element, {"sticky": "nsew", "children": [("Button.padding", {"sticky": "nsew", "children": [("Button.label", {"sticky": "nsew"})]})]})],
        )

    entry_normal = image(theme["input"], border=theme["border_quiet"], backdrop=theme["surface"])
    entry_focus = image(theme["input"], border=theme["border_focus"], backdrop=theme["surface"])
    entry_disabled = image(theme["surface"], border=theme["border_quiet"], backdrop=theme["surface"])
    style.element_create(
        "Rounded.Entry.field", "image", entry_normal,
        ("disabled", entry_disabled), ("focus", entry_focus), border=7, padding=1, sticky="nsew",
    )
    style.layout(
        "Rounded.TEntry",
        [("Rounded.Entry.field", {"sticky": "nsew", "children": [("Entry.padding", {"sticky": "nsew", "children": [("Entry.textarea", {"sticky": "nsew"})]})]})],
    )

    combo_normal = image(theme["input"], border=theme["border_quiet"], backdrop=theme["surface"])
    combo_focus = image(theme["input"], border=theme["border_focus"], backdrop=theme["surface"])
    combo_disabled = image(theme["surface"], border=theme["border_quiet"], backdrop=theme["surface"])
    style.element_create(
        "Rounded.Combo.field", "image", combo_normal,
        ("disabled", combo_disabled), ("focus", combo_focus), border=7, padding=1, sticky="nsew",
    )
    style.layout(
        "Rounded.TCombobox",
        [("Rounded.Combo.field", {"sticky": "nsew", "children": [
            ("Combobox.downarrow", {"side": "right", "sticky": "ns"}),
            ("Combobox.padding", {"sticky": "nsew", "children": [("Combobox.textarea", {"sticky": "nsew"})]}),
        ]})],
    )

    for orientation, sticky, trough_sticky in (("Vertical", "ns", "ns"), ("Horizontal", "ew", "ew")):
        trough = image(theme["input"], radius=4, border=theme["input"], backdrop=theme["input"], size=(10, 10))
        thumb = image(theme["border"], radius=4, border=theme["border"], backdrop=theme["input"], size=(10, 10))
        thumb_hover = image(theme["muted"], radius=4, border=theme["muted"], backdrop=theme["input"], size=(10, 10))
        trough_element = f"Thin.{orientation}.trough"
        thumb_element = f"Thin.{orientation}.thumb"
        style.element_create(trough_element, "image", trough, border=5, sticky=trough_sticky)
        style.element_create(thumb_element, "image", thumb, ("active", thumb_hover), border=5, sticky=sticky)
        style.layout(
            f"Thin.{orientation}.TScrollbar",
            [(trough_element, {"sticky": "nsew", "children": [(thumb_element, {"expand": "1", "sticky": sticky})]})],
        )
    root._docmarshal_style_images = images


def sync_embedded_width(canvas, window):
    """Re-map scrollable content even when switching tabs at the same size."""
    def fit(_event):
        canvas.itemconfigure(window, width=max(1, canvas.winfo_width()))
    for event in ("<Map>", "<Configure>"):
        canvas.bind(event, fit, add="+")


class RoundedSurface(tk.Frame):
    """Canvas-backed rounded outer surface with one simple content frame."""

    def __init__(self, parent, *, theme: dict, radius=11, fill=None, padding=0, border=None, elevation=2, auto_height=False, **kwargs):
        super().__init__(parent, background=theme["window"], borderwidth=0, highlightthickness=0, **kwargs)
        self._theme = theme
        self._radius = radius
        self._fill = fill or theme["surface"]
        self._border = border
        self._padding = padding
        self._elevation = elevation
        self._auto_height = auto_height
        self.canvas = tk.Canvas(
            self, background=theme["window"], borderwidth=0, highlightthickness=0,
            height=1 if auto_height else 276,
        )
        self.canvas.pack(fill="both", expand=True)
        self.content = tk.Frame(self.canvas, background=self._fill, borderwidth=0, highlightthickness=0)
        self._window = self.canvas.create_window((padding, padding), window=self.content, anchor="nw")
        self.bind("<Configure>", self._redraw)
        # Tk unmaps an embedded window when its notebook page is hidden. A
        # remap at the same size does not send Configure on every desktop.
        self.canvas.bind("<Map>", lambda _event: self._redraw(), add="+")
        if auto_height:
            self.content.bind("<Configure>", self._fit_content_height, add="+")
            self.after_idle(self._fit_content_height)

    def _fit_content_height(self, _event=None):
        requested = self.content.winfo_reqheight() + self._padding * 2 + self._elevation + 2
        if int(self.canvas.cget("height")) != requested:
            self.canvas.configure(height=requested)

    def _redraw(self, event=None):
        width = max(1, event.width if event else self.winfo_width())
        height = max(1, event.height if event else self.winfo_height())
        self.canvas.delete("surface")
        if self._elevation:
            _rounded_rectangle(
                self.canvas, 2 + self._elevation, 2 + self._elevation,
                width - 1, height - 1, radius=self._radius,
                fill=self._theme["window"], outline="", tags="surface",
            )
        _rounded_rectangle(
            self.canvas,
            1,
            1,
            width - 1 - self._elevation,
            height - 1 - self._elevation,
            radius=self._radius,
            fill=self._fill,
            outline=self._border or self._fill,
            width=1,
            tags="surface",
        )
        self.canvas.tag_lower("surface")
        inset = self._padding
        self.canvas.coords(self._window, inset, inset)
        window_options = {"width": max(1, width - inset * 2)}
        if not self._auto_height:
            window_options["height"] = max(1, height - inset * 2)
        self.canvas.itemconfigure(self._window, **window_options)


class CheckboxList(tk.Frame):
    """Scrollable checkbox rows with a small Listbox-compatible selection API."""

    _owns_mouse_wheel = True

    def __init__(self, parent, *, theme: dict, height=8, command=None, **kwargs):
        super().__init__(
            parent,
            background=theme["input"],
            borderwidth=0,
            highlightthickness=1,
            highlightbackground=theme["border"],
            highlightcolor=theme["border_focus"],
            **kwargs,
        )
        self._theme = theme
        self._command = command
        self._variables: list[tk.BooleanVar] = []
        self._buttons: list[tk.Checkbutton] = []
        row_height = 26
        self._canvas = tk.Canvas(
            self,
            background=theme["input"],
            borderwidth=0,
            highlightthickness=0,
            height=max(row_height * int(height), row_height),
            yscrollincrement=row_height,
            takefocus=False,
        )
        self._scrollbar = ttk.Scrollbar(
            self,
            orient="vertical",
            command=self._canvas.yview,
            style="Thin.Vertical.TScrollbar",
        )
        self._canvas.configure(yscrollcommand=self._scrollbar.set)
        self._scrollbar.pack(side="right", fill="y")
        self._canvas.pack(side="left", fill="both", expand=True)
        self._rows = tk.Frame(
            self._canvas,
            background=theme["input"],
            borderwidth=0,
            highlightthickness=0,
        )
        self._rows_window = self._canvas.create_window((0, 0), window=self._rows, anchor="nw")
        self._rows.bind("<Configure>", self._sync_scroll_region)
        sync_embedded_width(self._canvas, self._rows_window)
        self._bind_mouse_wheel(self._canvas)
        self._bind_mouse_wheel(self._rows)

    def _sync_scroll_region(self, _event=None) -> None:
        self._canvas.configure(scrollregion=self._canvas.bbox("all"))

    def _on_mouse_wheel(self, event) -> str:
        if getattr(event, "num", None) == 4 or getattr(event, "delta", 0) > 0:
            direction = -1
        elif getattr(event, "num", None) == 5 or getattr(event, "delta", 0) < 0:
            direction = 1
        else:
            return "break"
        self._canvas.yview_scroll(direction, "units")
        return "break"

    def _bind_mouse_wheel(self, widget) -> None:
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            widget.bind(sequence, self._on_mouse_wheel)

    def _notify_selection_changed(self) -> None:
        if self._command is not None:
            self._command()

    def insert(self, index, label: str) -> None:
        if index not in ("end", tk.END, len(self._buttons)):
            raise ValueError("CheckboxList rows can only be appended")
        variable = tk.BooleanVar(master=self, value=False)
        button = tk.Checkbutton(
            self._rows,
            text=str(label),
            variable=variable,
            command=self._notify_selection_changed,
            anchor="w",
            justify="left",
            background=self._theme["input"],
            foreground=self._theme["text"],
            activebackground=self._theme["surface_hover"],
            activeforeground=self._theme["text"],
            selectcolor=self._theme["selected"],
            disabledforeground=self._theme["muted"],
            highlightbackground=self._theme["input"],
            highlightcolor=self._theme["border_focus"],
            highlightthickness=1,
            borderwidth=0,
            relief="flat",
            padx=7,
            pady=3,
            takefocus=True,
            font=("Segoe UI", 9),
        )
        button.pack(fill="x", expand=True)
        self._bind_mouse_wheel(button)
        self._variables.append(variable)
        self._buttons.append(button)

    @staticmethod
    def _selection_index(index, length: int) -> int:
        if index in ("end", tk.END):
            return length - 1
        return int(index)

    def delete(self, first, last=None) -> None:
        if not self._buttons:
            return
        first_index = self._selection_index(first, len(self._buttons))
        last_index = first_index if last is None else self._selection_index(last, len(self._buttons))
        first_index = max(0, first_index)
        last_index = min(len(self._buttons) - 1, last_index)
        for button in self._buttons[first_index:last_index + 1]:
            button.destroy()
        del self._buttons[first_index:last_index + 1]
        del self._variables[first_index:last_index + 1]
        self._sync_scroll_region()
        self._canvas.yview_moveto(0)

    def curselection(self) -> tuple[int, ...]:
        return tuple(index for index, variable in enumerate(self._variables) if variable.get())

    def selection_set(self, first, last=None) -> None:
        if not self._variables:
            return
        first_index = self._selection_index(first, len(self._variables))
        last_index = first_index if last is None else self._selection_index(last, len(self._variables))
        for index in range(max(0, first_index), min(len(self._variables) - 1, last_index) + 1):
            self._variables[index].set(True)

    def yview(self):
        return self._canvas.yview()

    def yview_scroll(self, number, what) -> None:
        self._canvas.yview_scroll(number, what)


class SegmentedNavigation(ttk.Frame):
    """Accessible rounded navigation that delegates page ownership to the Notebook."""

    def __init__(self, parent, notebook: ttk.Notebook, tabs, *, theme: dict):
        super().__init__(parent, style="Navigation.TFrame", padding=(5, 4))
        self.notebook = notebook
        self.buttons = []
        for tab, label in tabs:
            button = ttk.Button(
                self,
                text=label,
                style="Segment.TButton",
                command=lambda selected=tab: self.notebook.select(selected),
                takefocus=True,
            )
            button.pack(side="left", padx=2)
            self.buttons.append((tab, button))
        self.notebook.bind("<<NotebookTabChanged>>", self._sync, add="+")
        self._sync()

    def _sync(self, _event=None):
        selected = self.notebook.select()
        for tab, button in self.buttons:
            button.configure(style="Selected.Segment.TButton" if str(tab) == selected else "Segment.TButton")


class RoundedButton(ttk.Button):
    """Native accessible button using the shared role-specific visual styles."""

    def __init__(
        self,
        parent,
        *,
        text,
        command,
        theme,
        role="utility",
        width=None,
        compact=False,
        radius=8,
    ):
        del theme, radius
        style_name = {
            "main": "PolishMain.TButton",
            "primary": "PolishPrimary.TButton",
            "secondary": "PolishSecondary.TButton",
            "utility": "PolishUtility.TButton",
            "warning": "PolishWarning.TButton",
            "danger": "PolishDanger.TButton",
        }[role]
        character_width = -max(1, (width - 22) // 8) if width else -1
        super().__init__(
            parent,
            text=text,
            command=command,
            style=style_name,
            width=character_width,
            takefocus=True,
            padding=(6, 4) if compact else (10, 6),
        )


class StatusCard(tk.Canvas):
    def __init__(self, parent, *, title, color, theme):
        super().__init__(
            parent,
            width=160,
            height=46,
            background=theme["window"],
            borderwidth=0,
            highlightthickness=0,
        )
        self._title = title
        self._value = "0"
        self._color = color
        self._theme = theme
        self.bind("<Configure>", lambda _event: self._draw())

    @property
    def value(self) -> str:
        return self._value

    def set_value(self, value) -> None:
        self._value = str(value)
        self._draw()

    def _draw(self):
        self.delete("all")
        width = max(2, self.winfo_width())
        _rounded_rectangle(
            self,
            1,
            1,
            width - 1,
            45,
            radius=10,
            fill=self._theme["raised"],
            outline=self._theme["raised"],
        )
        self.create_oval(12, 20, 18, 26, fill=self._color, outline="")
        self.create_text(25, 14, text=self._title, fill=self._theme["muted"], anchor="w", font=("Segoe UI", 8))
        self.create_text(25, 31, text=self._value, fill=self._color, anchor="w", font=("Segoe UI", 12, "bold"))


def _build_header(app, app_name, theme):
    app.header = header = ttk.Frame(app.root, style="Navigation.TFrame", padding=(14, 4))
    header.pack(fill="x", pady=(0, 4))
    if app.header_icon_image is not None:
        ttk.Label(header, image=app.header_icon_image, style="Navigation.TLabel").pack(side="left", padx=(0, 8))
    ttk.Label(header, text=app_name, style="Navigation.TLabel",
              font=("Segoe UI Variable Display", 15, "bold")).pack(side="left", padx=(0, 24))


def _build_command_row(app, theme):
    from .scanner import SCAN_MODE_COMBINED, SCAN_MODES

    bar = ttk.Frame(app.sort_tab, padding=(8, 3))
    bar.pack(fill="x", pady=(0, 5))
    app.queue_toggle = RoundedButton(bar, text="Hide queue", theme=theme, command=app._toggle_queue, compact=True)
    app.queue_toggle.pack(side="left")
    app.import_button = RoundedButton(bar, text="Import PDFs", theme=theme, role="primary",
                                      command=app.import_documents, compact=True)
    app.import_button.pack(side="left", padx=6)
    app.scan_button = RoundedButton(bar, text="Refresh incoming", theme=theme,
                                    command=app.scan_incoming, compact=True)
    app.scan_button.pack(side="left")
    app.bulk_ocr_button = RoundedButton(bar, text="Run OCR", command=app.run_ocr_on_all, theme=theme, compact=True)
    app.bulk_ocr_button.pack(side="left", padx=6)
    app.scanner_button = RoundedButton(bar, text="Scan", command=app.scan_documents,
                                      theme=theme, role="secondary", width=78, compact=True)
    app.scanner_button.pack(side="right")
    app.scan_mode_var = tk.StringVar(value=SCAN_MODE_COMBINED)
    app.scan_mode_box = ttk.Combobox(bar, textvariable=app.scan_mode_var, values=SCAN_MODES,
                                    width=27, state="readonly", style="Rounded.TCombobox")
    app.scan_mode_box.pack(side="right", padx=6)
    if not app.prefs["scan_enabled"]:
        app.scan_mode_box.pack_forget()
        app.scanner_button.pack_forget()
    app.recover_button = RoundedButton(bar, text="Recover session", command=app._recover_session,
                                       theme=theme, role="warning", compact=True)
    if app.session_load_error:
        app.recover_button.pack(side="left")


def _heading(parent, text=None, variable=None):
    row = ttk.Frame(parent, style="Borderless.TFrame", padding=(10, 8))
    row.pack(fill="x")
    label = ttk.Label(row, text=text, textvariable=variable, style="PaneTitle.TLabel", width=1, font=("Segoe UI", 11, "bold"))
    label.pack(side="left", fill="x", expand=True)
    return row


def _build_queue(app, theme):
    pane = app.sort_queue_pane
    app.queue_count = tk.StringVar()
    heading = _heading(pane, "Review queue")
    ttk.Label(heading, textvariable=app.queue_count, style="Glass.TLabel", foreground=theme["cyan"]).pack(side="right")
    search = ttk.Frame(pane, style="Borderless.TFrame", padding=(8, 1))
    search.pack(fill="x")
    ttk.Label(search, text="Find", style="Field.TLabel").pack(side="left", padx=(0, 5))
    app.sort_search_var = tk.StringVar()
    app.sort_search_entry = ttk.Entry(search, textvariable=app.sort_search_var, width=8, style="Rounded.TEntry")
    app.sort_search_entry.pack(side="left", fill="x", expand=True)
    app.sort_search_var.trace_add("write", app._search_changed)
    RoundedButton(search, text="×", command=lambda: app.sort_search_var.set(""), theme=theme, compact=True).pack(side="left")
    filters = ttk.Frame(pane, style="Borderless.TFrame", padding=(8, 6))
    filters.pack(fill="x")
    app.filter_var = tk.StringVar(value="Active")
    app.filter_box = ttk.Combobox(filters, values=FILTERS, textvariable=app.filter_var,
                                  state="readonly", width=8, style="Rounded.TCombobox")
    app.filter_box.pack(side="left", fill="x", expand=True)
    app.filter_box.bind("<<ComboboxSelected>>", lambda e: app._refresh_table())
    app.select_all_button = RoundedButton(filters, text="Select shown", command=app.select_all_visible,
                                          theme=theme, compact=True)
    app.select_all_button.pack(side="right", padx=(4, 0))
    bottom = ttk.Frame(pane, style="Borderless.TFrame", padding=(8, 7))
    bottom.pack(side="bottom", fill="x")
    ttk.Label(bottom, textvariable=app.selection_count_var, style="Glass.TLabel").pack(side="left")
    app.batch_approve_button = RoundedButton(bottom, text="File selected", command=app.batch_approve_ready,
                                             theme=theme, role="secondary", compact=True)
    app.batch_approve_button.pack(side="right")
    style = ttk.Style(pane)
    line_height = int(pane.tk.call("font", "metrics", ("Segoe UI", 10), "-linespace"))
    style.configure("Queue.Treeview", background=theme["surface"], fieldbackground=theme["surface"],
                    foreground=theme["text"], font=("Segoe UI", 10), borderwidth=0,
                    rowheight=max(76, line_height * 3 + 16), indent=0, relief="flat", bordercolor=theme["surface"])
    style.layout("Queue.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
    style.layout("Queue.Treeview.Item", [("Treeitem.padding", {"sticky": "nswe", "children": [
        ("Treeitem.text", {"sticky": "nswe"})]})])
    style.configure("Queue.Treeview.Item", padding=(10, 2))
    style.map("Queue.Treeview", background=[("selected", theme["selected"])],
              foreground=[("selected", theme["text"])])
    app.table = ttk.Treeview(pane, show="tree", selectmode="extended", style="Queue.Treeview")
    app.table.column("#0", width=100, minwidth=1, stretch=True)
    for tag, color in (("ready_for_review", "teal"), ("needs_review", "warning"), ("failed", "danger"),
                       ("approved", "secondary"), ("not_dot", "muted"), ("duplicate", "muted")):
        app.table.tag_configure(tag, foreground=theme[color])
    app.table.tag_configure("alternate", background=theme["raised"])
    scroll = ttk.Scrollbar(pane, orient="vertical", command=app.table.yview, style="Thin.Vertical.TScrollbar")
    scroll.pack(side="right", fill="y")
    app.table.configure(yscrollcommand=scroll.set)
    app.table.pack(fill="both", expand=True, padx=(4, 0))
    app.table.bind("<<TreeviewSelect>>", app._on_selection)
    app.table.bind("<Double-1>", lambda event: app.open_pdf())
    app.table.bind("<Control-a>", lambda e: app.select_all_visible() or "break")


def _build_viewer(app, theme):
    heading = _heading(app.sort_viewer_pane, variable=app.source_filename_var)
    app.open_pdf_button = RoundedButton(heading, text="Open PDF", command=app.open_pdf, theme=theme, compact=True)
    app.open_pdf_button.pack(side="right")
    toolbar = ttk.Frame(app.sort_viewer_pane, style="Borderless.TFrame", padding=(8, 2))
    toolbar.pack(side="bottom", fill="x", pady=(0, 4))
    RoundedButton(toolbar, text="−", command=lambda: app._change_sort_zoom(-0.25), theme=theme, width=32, compact=True).pack(side="left")
    app.ocr_button = RoundedButton(toolbar, text="OCR PDF", command=app.run_ocr_on_selected, theme=theme, compact=True)
    app.ocr_button.pack(side="right")
    app.sort_zoom_var = tk.StringVar(value="100%")
    ttk.Label(toolbar, textvariable=app.sort_zoom_var, style="Glass.TLabel", width=6, anchor="center").pack(side="left")
    RoundedButton(toolbar, text="+", command=lambda: app._change_sort_zoom(0.25), theme=theme, role="utility", width=32, compact=True).pack(side="left", padx=2)
    RoundedButton(toolbar, text="Fit", command=app._fit_sort_page, theme=theme, role="secondary", width=48, compact=True).pack(side="left", padx=2)
    RoundedButton(toolbar, text="↶", command=lambda: app._rotate_sort_page(-90), theme=theme, role="utility", width=32, compact=True).pack(side="left", padx=(8, 2))
    RoundedButton(toolbar, text="↷", command=lambda: app._rotate_sort_page(90), theme=theme, role="utility", width=32, compact=True).pack(side="left", padx=2)


    navigation = ttk.Frame(app.sort_viewer_pane, style="Borderless.TFrame", padding=(10, 9))
    navigation.pack(side="bottom", fill="x")
    RoundedButton(navigation, text="‹ Previous", command=lambda: app._turn_sort_page(-1), theme=theme, role="secondary", width=92, compact=True).pack(side="left")
    app.sort_page_status_var = tk.StringVar(value="No document selected")
    ttk.Label(navigation, textvariable=app.sort_page_status_var, style="Glass.TLabel", anchor="center").pack(
        side="left", fill="x", expand=True, padx=8
    )
    RoundedButton(navigation, text="Next ›", command=lambda: app._turn_sort_page(1), theme=theme, role="secondary", width=82, compact=True).pack(side="right")
    frame = ttk.Frame(app.sort_viewer_pane, style="Borderless.TFrame")
    frame.pack(fill="both", expand=True, padx=10)
    app.sort_page_canvas = tk.Canvas(
        frame,
        background=theme["input"],
        highlightthickness=0,
    )
    vertical = ttk.Scrollbar(frame, orient="vertical", command=app.sort_page_canvas.yview, style="Thin.Vertical.TScrollbar")
    horizontal = ttk.Scrollbar(frame, orient="horizontal", command=app.sort_page_canvas.xview, style="Thin.Horizontal.TScrollbar")
    app.sort_page_canvas.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
    app._bind_canvas_mouse_wheel(app.sort_page_canvas)
    app.sort_page_canvas.bind("<Configure>", app._preview_resized)
    app.sort_page_canvas.grid(row=0, column=0, sticky="nsew")
    vertical.grid(row=0, column=1, sticky="ns")
    horizontal.grid(row=1, column=0, sticky="ew")
    frame.rowconfigure(0, weight=1)
    frame.columnconfigure(0, weight=1)
    app.sort_page_index = 0
    app.sort_page_count = 0
    app.sort_page_image = None
    app.sort_zoom_factor = 1.0
    app.sort_page_rotations = {}
    app.sort_preview_generation = 0
    app._set_sort_page_message("No document selected\n\nChoose a queue row to preview its PDF.")


def _build_inspector(app, document_type_choices, document_type_labels, theme: dict) -> None:
    pane = app.sort_inspector_pane
    heading = _heading(pane, "Review details")
    app.review_state = tk.StringVar()
    ttk.Label(heading, textvariable=app.review_state, style="Glass.TLabel",
              foreground=theme["cyan"]).pack(side="right")
    app.sort_action_footer = actions = ttk.Frame(pane, style="Raised.TFrame", padding=(12, 9))
    actions.pack(side="bottom", fill="x", padx=4, pady=(0, 4))
    app.path_label = ttk.Label(actions, textvariable=app.destination_var,
                               style="Raised.TLabel", foreground=theme["secondary"], anchor="w")
    app.path_label.pack(fill="x")
    target = ttk.Label(actions, textvariable=app.proposed_filename_var, style="Raised.TLabel",
                       font=("Segoe UI", 10, "bold"), foreground=theme["text"], anchor="w")
    target.pack(fill="x", pady=(3, 8))
    actions.bind("<Configure>", lambda e: [w.configure(wraplength=max(100, e.width-30)) for w in (app.path_label, target)])
    app.approve_button = RoundedButton(actions, text="Approve and file copy", command=app._primary_action,
                                       theme=theme, role="main")
    app.approve_button.configure(padding=(12, 9))
    app.approve_button.pack(fill="x")
    app.aux_actions = aux = ttk.Frame(actions, style="Raised.TFrame")
    aux.pack(fill="x", pady=(6, 0))
    app.save_correction_button = RoundedButton(aux, text="Save draft", command=app.save_correction,
                                               theme=theme, role="secondary", compact=True)
    app.save_correction_button.pack(side="left", fill="x", expand=True)
    app.open_destination_button = RoundedButton(aux, text="Open folder", command=app.open_destination, theme=theme, compact=True)
    app.open_destination_button.pack(side="right", fill="x", expand=True, padx=(6, 0))
    from tkinter.scrolledtext import ScrolledText
    app.selection_panel = panel = ttk.Frame(pane, style="Borderless.TFrame", padding=10)
    app.bulk_remove_button = RoundedButton(panel, text="Remove selected", command=app.mark_selected_not_dot,
                                           theme=theme, role="danger", compact=True)
    app.bulk_remove_button.pack(side="bottom", fill="x", pady=(8, 0))
    app.selection_details = ScrolledText(panel, wrap="char", font=("Segoe UI", 10), relief="flat",
                                        fg=theme["text"], bg=theme["surface"], padx=6, pady=6, width=10)
    app.selection_details.pack(fill="both", expand=True)
    app.selection_details.tag_configure("title", foreground=theme["cyan"], font=("Segoe UI", 10, "bold"))
    app.selection_details.tag_configure("muted", foreground=theme["secondary"])
    app.inspector_region = inspector_region = ttk.Frame(app.sort_inspector_pane, style="Borderless.TFrame")
    inspector_region.pack(fill="both", expand=True)
    app.inspector_canvas = tk.Canvas(
        inspector_region,
        background=theme["surface"],
        highlightthickness=0,
        borderwidth=0,
    )
    inspector_scrollbar = ttk.Scrollbar(
        inspector_region,
        orient="vertical",
        command=app.inspector_canvas.yview,
        style="Thin.Vertical.TScrollbar",
    )
    app.inspector_canvas.configure(yscrollcommand=inspector_scrollbar.set, yscrollincrement=18)
    inspector_scrollbar.pack(side="right", fill="y")
    app.inspector_canvas.pack(side="left", fill="both", expand=True)
    inspector = ttk.Frame(app.inspector_canvas, style="Borderless.TFrame", padding=(14, 4))
    inspector_window = app.inspector_canvas.create_window((0, 0), window=inspector, anchor="nw")
    inspector.bind(
        "<Configure>",
        lambda _event: app.inspector_canvas.configure(scrollregion=app.inspector_canvas.bbox("all")),
    )
    sync_embedded_width(app.inspector_canvas, inspector_window)
    app._bind_canvas_mouse_wheel(app.inspector_canvas)
    app.matched_unit_var = tk.StringVar()
    app.evidence_var = tk.StringVar()
    app.match_label = ttk.Label(inspector, textvariable=app.matched_unit_var, style="Glass.TLabel",
                                font=("Segoe UI", 10, "bold"), foreground=theme["text"])
    app.match_label.pack(fill="x", pady=(0, 4))
    evidence = ttk.Label(inspector, textvariable=app.evidence_var, style="Glass.TLabel",
                         foreground=theme["secondary"])
    evidence.pack(fill="x", pady=(0, 7))
    app.reason_label = ttk.Label(inspector, textvariable=app.reason_var, style="Raised.TLabel",
                                 padding=(9, 7), foreground=theme["warning"])
    app.reason_label.pack(fill="x", pady=(0, 10))
    inspector.bind("<Configure>", lambda e: [w.configure(wraplength=max(100, e.width-50))
                   for w in (app.match_label, evidence, app.reason_label)], add="+")
    app.subject_field_label_var = tk.StringVar(value="Unit")
    app.unit_row = ttk.Frame(inspector, style="Borderless.TFrame")
    app.unit_row.pack(fill="x")
    ttk.Label(app.unit_row, textvariable=app.subject_field_label_var, style="Field.TLabel").pack(anchor="w")
    unit_entry = ttk.Entry(app.unit_row, textvariable=app.unit_var, style="Rounded.TEntry", width=8)
    unit_entry.pack(side="left", expand=True, fill="x", pady=(2, 6))
    app.add_asset_button = RoundedButton(app.unit_row, text="+ Asset", command=app.add_new_asset,
                                         theme=theme, compact=True)
    app.add_asset_button.pack(side="right", padx=(6, 0), pady=(2, 6))
    app.unit_entry = unit_entry
    app.type_label = ttk.Label(inspector, text="Document type", style="Field.TLabel")
    app.type_label.pack(anchor="w")
    document_type_box = ttk.Combobox(
        inspector,
        textvariable=app.type_var,
        values=tuple(document_type_labels[code] for code in document_type_choices),
        state="readonly",
        style="Rounded.TCombobox",
    )
    document_type_box.pack(fill="x", pady=(2, 6))
    document_type_box.bind("<<ComboboxSelected>>", app._on_review_document_type_changed)
    pair = ttk.Frame(inspector, style="Borderless.TFrame")
    pair.pack(fill="x")
    date_group = ttk.Frame(pair, style="Borderless.TFrame")
    date_group.pack(side="left", fill="x", expand=True, padx=(0, 4))
    app.date_field_label_var = tk.StringVar(value="Controlling Date")
    ttk.Label(date_group, textvariable=app.date_field_label_var, style="Field.TLabel").pack(anchor="w")
    app.date_entry = date_entry = ttk.Combobox(date_group, textvariable=app.date_var, width=11, style="Rounded.TCombobox")
    date_entry.pack(fill="x", pady=(2, 6))
    app.page_group = page_group = ttk.Frame(pair, style="Borderless.TFrame")
    page_group.pack(side="left", fill="x", expand=True, padx=(4, 0))
    ttk.Label(page_group, text="Additional Page", style="Field.TLabel").pack(anchor="w")
    app.page_box = ttk.Combobox(
        page_group, width=5, textvariable=app.page_var, values=PAGE_SUFFIXES, style="Rounded.TCombobox",
    )
    app.page_box.pack(fill="x", pady=(2, 6))
    app.type_box = document_type_box
    app.training_record_frame = ttk.Frame(inspector, style="Borderless.TFrame")
    app.training_topics_heading_var = tk.StringVar(value="Training Topics  •  0 selected")
    app.training_attendees_heading_var = tk.StringVar(value="Employees Attending  •  0 selected")
    training_topics = ttk.Frame(app.training_record_frame, style="Borderless.TFrame")
    training_topics.pack(fill="x", pady=(0, 7))
    training_topics.columnconfigure(0, weight=1)
    ttk.Label(
        training_topics, textvariable=app.training_topics_heading_var, style="Field.TLabel",
        foreground=theme["cyan"],
    ).grid(row=0, column=0, sticky="w")
    app.training_topics_list = CheckboxList(
        training_topics,
        theme=theme,
        height=4,
        command=app._update_training_selection_summary,
    )
    app.training_topics_list.grid(row=1, column=0, sticky="nsew", pady=(2, 0))
    attendee_tools = ttk.Frame(app.training_record_frame, style="Raised.TFrame", padding=(8, 7))
    attendee_tools.pack(fill="x", pady=(0, 7))
    attendee_filters = ttk.Frame(attendee_tools, style="Raised.TFrame")
    attendee_filters.pack(fill="x")
    attendee_filters.columnconfigure(0, weight=1)
    attendee_filters.columnconfigure(1, weight=1)
    search_group = ttk.Frame(attendee_filters, style="Raised.TFrame")
    search_group.grid(row=0, column=0, sticky="ew", padx=(0, 4))
    ttk.Label(search_group, text="Find attendees", style="Field.TLabel").pack(anchor="w")
    app.training_employee_search_var = tk.StringVar()
    training_employee_search = ttk.Entry(
        search_group,
        textvariable=app.training_employee_search_var,
        style="Rounded.TEntry",
    )
    training_employee_search.pack(fill="x", pady=(2, 0))
    training_employee_search.bind(
        "<KeyRelease>", lambda _event: app._render_training_attendees()
    )
    position_group = ttk.Frame(attendee_filters, style="Raised.TFrame")
    position_group.grid(row=0, column=1, sticky="ew", padx=(4, 0))
    ttk.Label(position_group, text="Position", style="Field.TLabel").pack(anchor="w")
    app.training_position_filter_var = tk.StringVar(value="All Positions")
    app.training_position_filter_box = ttk.Combobox(
        position_group,
        textvariable=app.training_position_filter_var,
        values=("All Positions",),
        state="readonly",
        style="Rounded.TCombobox",
    )
    app.training_position_filter_box.pack(fill="x", pady=(2, 0))
    app.training_position_filter_box.bind(
        "<<ComboboxSelected>>", lambda _event: app._render_training_attendees()
    )
    attendee_actions = ttk.Frame(attendee_tools, style="Raised.TFrame")
    attendee_actions.pack(fill="x", pady=(7, 0))
    for column in range(2):
        attendee_actions.columnconfigure(column, weight=1)
    for index, button in enumerate((
        RoundedButton(attendee_actions, text="Eligible by Date", command=app._select_eligible_training_attendees, theme=theme, role="secondary", compact=True),
        RoundedButton(attendee_actions, text="Select Shown", command=app._select_visible_training_attendees, theme=theme, role="utility", compact=True),
        RoundedButton(attendee_actions, text="Clear Shown", command=app._clear_visible_training_attendees, theme=theme, role="utility", compact=True),
        RoundedButton(attendee_actions, text="Clear All", command=app._clear_all_training_attendees, theme=theme, role="utility", compact=True),
    )):
        row, column = divmod(index, 2)
        button.grid(
            row=row,
            column=column,
            sticky="ew",
            padx=(0 if column == 0 else 3, 0 if column == 1 else 3),
            pady=(0 if row == 0 else 5, 0),
        )
    training_attendees = ttk.Frame(app.training_record_frame, style="Borderless.TFrame")
    training_attendees.pack(fill="x")
    training_attendees.columnconfigure(0, weight=1)
    ttk.Label(
        training_attendees, textvariable=app.training_attendees_heading_var, style="Field.TLabel",
        foreground=theme["cyan"],
    ).grid(row=0, column=0, sticky="w")
    app.training_attendees_list = CheckboxList(
        training_attendees,
        theme=theme,
        height=5,
        command=app._update_training_selection_summary,
    )
    app.training_attendees_list.grid(row=1, column=0, sticky="nsew", pady=(2, 0))
    app.training_selection_summary_var = tk.StringVar(value="Select topics and employees to create training records.")
    details = ttk.Frame(app.training_record_frame, style="Borderless.TFrame")
    details.pack(fill="x", pady=(2, 7), before=training_topics)
    app.training_record_vars = {
        "instructor": tk.StringVar(),
        "location": tk.StringVar(value=training_site(app.config, True)),
        "notes": tk.StringVar(),
    }
    for column, (field, label) in enumerate((
        ("instructor", "Instructor"), ("location", "Location"), ("notes", "Notes"),
    )):
        details.columnconfigure(column, weight=1)
        host = ttk.Frame(details, style="Borderless.TFrame")
        host.grid(row=0, column=column, sticky="ew", padx=(0 if column == 0 else 4, 4 if column < 2 else 0))
        ttk.Label(host, text=label, style="Field.TLabel").pack(anchor="w")
        ttk.Entry(host, textvariable=app.training_record_vars[field], style="Rounded.TEntry").pack(fill="x", pady=(2, 0))
    app.training_record_frame.pack_forget()
    for entry in (unit_entry, date_entry):
        entry.bind("<Return>", app._advance_field)
        entry.bind("<KP_Enter>", app._advance_field)
    app.review_extras = extra = ttk.Frame(inspector, style="Borderless.TFrame")
    extra.pack(fill="x", pady=10)
    app.duplicate_button = RoundedButton(extra, text="Duplicate", command=app.mark_selected_duplicate,
                                         theme=theme, role="warning", compact=True)
    app.not_dot_button = RoundedButton(extra, text="Remove", command=app.mark_selected_not_dot,
                                       theme=theme, role="danger", compact=True)
    app.discard_button = RoundedButton(extra, text="Undo edits", command=app._discard_edits, theme=theme, compact=True)
    for widget in (app.duplicate_button, app.not_dot_button, app.discard_button):
        widget.pack(side="left", fill="x", expand=True, padx=2)
    app._bind_mouse_wheel_to_widget_tree(app.inspector_canvas, inspector)
    for variable in (app.unit_var, app.type_var, app.date_var, app.page_var, *app.training_record_vars.values()):
        variable.trace_add("write", app._review_edited)


def build_application_ui(app, *, app_name: str, theme: dict, document_type_choices, document_type_labels) -> None:
    app._configure_theme()
    _build_header(app, app_name, theme)
    app.navigation = ttk.Notebook(app.root, style="Polished.TNotebook")
    app.navigation.pack(fill="both", expand=True, padx=8, pady=(0, 8))
    app.sort_tab, app.database_tab, app.training_tab, app.settings_tab, app.binder_tab = (
        ttk.Frame(app.navigation) for _ in range(5)
    )
    app.dashboard_tab = ttk.Frame(app.navigation)
    primary_tabs = (
        (app.sort_tab, "Sort"),
        (app.dashboard_tab, "Dashboard"),
        (app.database_tab, "Database"),
        (app.training_tab, "Training"),
        (app.settings_tab, "Settings"),
        (app.binder_tab, "Virtual Binder"),
    )
    if not app.prefs["training_enabled"]:
        primary_tabs = tuple(pair for pair in primary_tabs if pair[0] != app.training_tab)
    for tab, label in primary_tabs:
        app.navigation.add(tab, text=label)
    app.segmented_navigation = SegmentedNavigation(
        app.header,
        app.navigation,
        primary_tabs,
        theme=theme,
    )
    app.segmented_navigation.pack(side="left")
    app.navigation.bind("<<NotebookTabChanged>>", app._on_tab_changed, add="+")
    _build_command_row(app, theme)

    app.status_var = tk.StringVar(
        value="Scan, import PDFs or refresh Incoming to begin.    Ctrl+S saves edits.    Ctrl+Enter files a document."
    )
    status = ttk.Frame(app.sort_tab, style="StatusBar.TFrame", padding=(12, 6))
    app.sort_status_bar = status
    status.pack(side="bottom", fill="x", padx=8)
    app.progress = ttk.Progressbar(status, mode="determinate", length=110)
    app.progress_text = ttk.Label(status, text="", style="StatusBar.TLabel")
    ttk.Label(status, text="●", foreground=theme["teal"], style="StatusBar.TLabel").pack(side="left")
    ttk.Label(status, textvariable=app.status_var, style="StatusBar.TLabel").pack(side="left", fill="x", expand=True, padx=7)
    RoundedButton(
        status, text="Reset Layout", command=app._reset_sort_panes,
        theme=theme, role="utility", width=96, compact=True,
    ).pack(side="right")

    app.sort_workspace = ttk.Panedwindow(app.sort_tab, orient="horizontal")
    app.sort_workspace.pack(fill="both", expand=True, padx=8, pady=(0, 6))
    app.sort_queue_surface = RoundedSurface(app.sort_workspace, theme=theme, radius=11, fill=theme["surface"], padding=5, border=theme["border"], width=500)
    app.sort_viewer_surface = RoundedSurface(app.sort_workspace, theme=theme, radius=11, fill=theme["surface"], padding=5, border=theme["border"], width=760)
    app.sort_inspector_surface = RoundedSurface(app.sort_workspace, theme=theme, radius=11, fill=theme["surface"], padding=5, border=theme["border"], width=500)
    app.sort_queue_pane = app.sort_queue_surface.content
    app.sort_viewer_pane = app.sort_viewer_surface.content
    app.sort_inspector_pane = app.sort_inspector_surface.content
    for pane, weight in ((app.sort_queue_surface, 24), (app.sort_viewer_surface, 43), (app.sort_inspector_surface, 33)):
        app.sort_workspace.add(pane, weight=weight)

    app.selection_count_var = tk.StringVar(value="0 selected")
    app.owner_status_var = tk.StringVar(value="No document selected")
    app.unit_var, app.type_var, app.date_var, app.page_var = (tk.StringVar() for _ in range(4))
    app.destination_var = tk.StringVar()
    app.reason_var = tk.StringVar()
    app.source_filename_var = tk.StringVar(value="—")
    app.proposed_filename_var = tk.StringVar(value="—")
    _build_queue(app, theme)
    _build_viewer(app, theme)
    _build_inspector(app, document_type_choices, document_type_labels, theme)
    app._set_review_action_state(False)
    app.sort_workspace.bind("<Map>", app._initial_sort_layout)
    app._build_database_tab()
    app._build_training_tab()
    app._build_settings_tab()
    app._build_binder_tab()
    app._build_dashboard()
