"""Selection, editable review state and destination preview for the Sort workspace."""
from __future__ import annotations

import json
import tkinter as tk
from datetime import datetime
from pathlib import Path

from .database import lookup_unit
from .preferences import training_site
from .gui_model import ARCHIVED, record_key
from .review import apply_correction


class SortWorkspace:
    def _primary_action(self):
        action = {
            "batch": self.batch_approve_ready,
            "open": self.open_destination,
            "conflict": self.open_destination,
            "restore": self.restore_selected,
            "ocr": self.run_ocr_on_selected,
            "file": self.approve_selected,
        }
        action[self._primary_mode]()

    def _discard_edits(self):
        if self._edited and not self._multiple_selected() and not self._busy():
            self._drafts.pop(self._selected_source(), None)
            self._edited = False
            self._loaded_result = None
            self._on_selection()

    def _show_single_review(self):
        if self.selection_panel.winfo_manager():
            self.selection_panel.pack_forget()
            self.inspector_region.pack(fill="both", expand=True)
        if not self.aux_actions.winfo_manager():
            self.aux_actions.pack(fill="x", pady=(6, 0))
        if not self.save_correction_button.winfo_manager():
            self.save_correction_button.pack(side="left", fill="x", expand=True, before=self.open_destination_button)
        if not self.review_extras.winfo_manager():
            self.review_extras.pack(fill="x", pady=10)

    def _show_selection_summary(self):
        self._remember_edits()
        self._edited = False
        self._loaded_result = None
        self.sort_preview_generation += 1
        self.preview_source = None
        self.sort_page_count = 0
        self.sort_page_status_var.set("Multiple files")
        self.source_filename_var.set("Selected documents")
        self._set_sort_page_message("Select a single document to see its PDF.")
        self._primary_mode = "batch"
        self.inspector_region.pack_forget()
        self.selection_panel.pack(fill="both", expand=True)
        self.aux_actions.pack_forget()
        selected = self._selected_results()
        ready = self._batch_candidates()
        keys = {record_key(item) for item in ready}
        skipped = [item for item in selected if record_key(item) not in keys]
        self.review_state.set(f"{len(selected)} selected")
        self.destination_var.set(f"{len(ready)} eligible  ·  {len(skipped)} excluded")
        self.proposed_filename_var.set("Review each destination before filing")
        self.approve_button.configure(text=("File 1 selected copy" if len(ready) == 1 else f"File {len(ready)} selected copies"))
        listing = self.selection_details
        listing.configure(state="normal")
        listing.delete("1.0", "end")
        for title, items in (("Ready to file", ready), ("Excluded", skipped)):
            if items:
                listing.insert("end", f"{title}  ·  {len(items)}\n\n", "title")
            for item in items:
                listing.insert("end", Path(item["source_file"]).name + "\n")
                detail = item.get("proposed_destination") if items is ready else self._humanize_user_text(item["status"])
                listing.insert("end", f"{detail}\n\n", "muted")
        listing.configure(state="disabled")
        self._set_review_action_state(True)

    def _initial_sort_layout(self, event):
        if not getattr(self, "_laid_out", False):
            self._laid_out = True
            self.root.after_idle(lambda: self._reset_sort_panes(restore=True))

    def _toggle_queue(self):
        if len(self.sort_workspace.panes()) == 3:
            self._persist_sash_positions()
            self.sort_workspace.forget(self.sort_queue_surface)
            self.queue_toggle.configure(text="Show queue")
        else:
            self.sort_workspace.insert(0, self.sort_queue_surface, weight=24)
            self.queue_toggle.configure(text="Hide queue")
        self._reset_sort_panes(restore=True)

    def _reset_sort_panes(self, restore=False):
        self.sort_workspace.update_idletasks()
        width = self.sort_workspace.winfo_width()
        if len(self.sort_workspace.panes()) == 2:
            self.sort_workspace.sashpos(0, min(width-330, round(width * .62)))
        else:
            left = max(224, round(width * .24))
            right = width - max(322, round(width * .33))
            if restore and self._sash_positions:
                a, b = self._sash_positions
                if 218 <= a < b-280 and b <= width-310:
                    left, right = a, b
            self.sort_workspace.sashpos(0, left)
            self.sort_workspace.sashpos(1, right)
        if self._selected_result():
            self.root.after_idle(self._render_selected_sort_page)

    def _persist_sash_positions(self) -> None:
        """Layout preferences must never write to the review session."""
        if not hasattr(self, "sort_workspace"):
            return
        try:
            self.sort_workspace.update_idletasks()
            self._sash_positions = (
                self.sort_workspace.sashpos(0),
                self.sort_workspace.sashpos(1),
            )
            self.layout_path.parent.mkdir(parents=True, exist_ok=True)
            self.layout_path.write_text(json.dumps(self._sash_positions), encoding="utf-8")
        except (OSError, tk.TclError):
            pass

    def _set_review_action_state(self, selected: bool) -> None:
        result = self._selected_result() if selected else None
        available = bool(result) and not self._busy()
        status = result.get("status") if result else None
        single = available and not self._multiple_selected()
        editable = single and status not in ARCHIVED
        preview = not hasattr(self, "preview_pool") or getattr(self, "preview_source", None) == self._selected_source()
        states = {
            "open_pdf_button": single,
            "open_destination_button": single and bool(getattr(self, "_target_path", None) or result.get("proposed_destination")),
            "ocr_button": editable,
            "add_asset_button": editable and self._document_type_code(self.type_var.get()) != "CAL" if hasattr(self, "type_var") else False,
            "save_correction_button": editable,
            "approve_button": editable and preview and getattr(self, "_target_valid", True),
            "batch_approve_button": available and bool(self._batch_candidates()) if hasattr(self, "row_sources") else False,
            "duplicate_button": editable,
            "not_dot_button": available and status not in ARCHIVED,
            "bulk_remove_button": available and not single and all(
                row.get("status") not in ARCHIVED for row in self._selected_results()
            ),
            "discard_button": editable and getattr(self, "_edited", False),
        }
        mode = getattr(self, "_primary_mode", "file")
        if mode == "batch":
            states["approve_button"] = states["batch_approve_button"]
        elif mode == "restore":
            states["approve_button"] = single and status in {"duplicate", "not_dot"}
        elif mode == "open":
            states["approve_button"] = states["open_destination_button"]
        elif mode == "ocr":
            states["approve_button"] = states["ocr_button"]
        elif mode == "conflict":
            states["approve_button"] = editable
        for name, enabled in states.items():
            widget = getattr(self, name, None)
            if widget is not None:
                widget.configure(state="normal" if enabled else "disabled")

    def _multiple_selected(self):
        return hasattr(self, "table") and len(self.table.selection()) > 1

    def _batch_candidates(self):
        return [item for item in self._selected_results()
                if item.get("status") == "ready_for_review" and item.get("document_type") != "TRAINING"
                and item.get("subject_type") != "employees" and item.get("proposed_destination")]

    def _search_changed(self, *_):
        if self._search_timer:
            self.root.after_cancel(self._search_timer)
        self._search_timer = self.root.after(140, self._refresh_table)

    def _refresh_table(self) -> None:
        selected_source = self._selected_source()
        self.table.delete(*self.table.get_children())
        self.row_sources.clear()
        search = self.sort_search_var.get().strip().casefold()
        for index, item in enumerate(self.model.filtered(self.filter_var.get())):
            source = item.get("source_file", "")
            kind = item.get("document_type")
            label = self._document_type_label(kind) if kind else "Unclassified"
            subject = item.get("subject_id") or item.get("unit")
            if subject:
                label = f"{'Tool' if kind == 'CAL' else 'Unit'} {subject}  ·  {label}"
            if search and search not in " ".join([label, Path(source).name, *(
                str(item.get(key, "")) for key in ("proposed_filename", "proposed_destination",
                                                   "asset_owner", "controlling_date", "document_type")
            )]).casefold():
                continue
            status = item.get("status", "")
            note = self._humanize_user_text(status)
            if status == "needs_review":
                if kind == "TRAINING":
                    note = "Confirm attendees"
                elif any("DATE" in r for r in item.get("reasons", ())):
                    note = "Check date"
                elif any("UNIT" in r for r in item.get("reasons", ())):
                    note = "Check unit"
            elif status == "ready_for_review":
                note = "Ready to file"
            item_id = f"row-{index}"
            tags = (status, "alternate") if len(self.row_sources) % 2 else (status,)
            self.table.insert("", "end", iid=item_id, tags=tags,
                              text=f"{label}\n{Path(source).name}\n●  {note}")
            self.row_sources[item_id] = record_key(item)
            if record_key(item) == selected_source:
                self.table.selection_set(item_id)
        children = self.table.get_children()
        self.queue_count.set(f"{len(children)} shown")
        if children:
            first = (self.table.selection() or children)[0]
            self.table.selection_set(first)
            self.table.focus(first)
            self.table.see(first)
            self._on_selection()
        else:
            self._clear_sort_selection()

    @staticmethod
    def _display_date(value: str | None) -> str:
        if not value:
            return ""
        try:
            return datetime.strptime(value, "%Y-%m-%d").strftime("%m/%d/%Y")
        except ValueError:
            return value

    def _selected_source(self) -> str | None:
        selected = self.table.selection()
        return self.row_sources.get(selected[0]) if selected else None

    def _selected_results(self) -> list[dict]:
        selected = set(self.table.selection())
        sources = [
            self.row_sources[item_id]
            for item_id in self.table.get_children()
            if item_id in selected and item_id in self.row_sources
        ]
        results_by_source = {
            record_key(item): item
            for item in self.model.results
        }
        return [results_by_source[source] for source in sources if source in results_by_source]

    def select_all_visible(self) -> None:
        children = self.table.get_children()
        if children:
            self.table.selection_set(children)

    def _selected_result(self) -> dict | None:
        source = self._selected_source()
        if source is None:
            return None
        return next((item for item in self.model.results if record_key(item) == source), None)

    def _on_selection(self, _event=None) -> None:
        count = len(self.table.selection())
        self.selection_count_var.set(f"{count} selected")
        result = self._selected_result()
        if not result:
            self._clear_sort_selection()
            return
        self.batch_approve_button.configure(text=f"File {len(self._batch_candidates())} ready")
        if count > 1:
            self._show_selection_summary()
            return
        if self._loaded_result is result:
            self._set_review_action_state(True)
            return
        self._show_single_review()
        self._remember_edits()
        self._loading = True
        self._loaded_result = result
        self.training_employee_search_var.set("")
        self.training_position_filter_var.set("All Positions")
        self._training_choice_source = None
        self.preview_source = None
        self.inspector_canvas.yview_moveto(0)
        draft = self._drafts.get(record_key(result))
        if draft and draft["hash"] != result.get("source_sha256"):
            self._drafts.pop(record_key(result), None)
            draft = None
        self._edited = bool(draft)
        fields = draft["fields"] if draft else (
            result.get("subject_id") if result.get("subject_type") == "tool" else result.get("unit"),
            self._document_type_label(result.get("document_type")),
            self._display_date(result.get("controlling_date")), result.get("page_suffix"),
        )
        for variable, value in zip((self.unit_var, self.type_var, self.date_var, self.page_var), fields):
            variable.set(value or "")
        values = draft["training_values"] if draft else result.get("training_values") or {}
        for field, variable in self.training_record_vars.items():
            variable.set(values.get(field, training_site(self.config, True) if field == "location" else ""))
        self._sync_review_field_labels()
        self.source_filename_var.set(Path(result["source_file"]).name)
        dates = result.get("date_evidence", [])
        self.date_entry.configure(values=tuple(dict.fromkeys(self._display_date(d["value"]) for d in dates)))
        lines = [entry.replace(f"Unit {result.get('unit')} · UNIT:{result.get('unit')}", "Unit number on PDF")
                 for entry in result.get("match_evidence", [])]
        lines += [f"Page {d['page']} · {d['label']}  {self._display_date(d['value'])}" for d in dates]
        self.evidence_var.set("\n".join(dict.fromkeys(lines)) or "Check the fields against the PDF.")
        self._loading = False
        self.sort_page_index = 0
        self._update_target()
        self._render_selected_sort_page()

    def _remember_edits(self):
        previous = self._loaded_result
        if not self._edited or not previous or previous.get("status") in ARCHIVED:
            return
        self._drafts[record_key(previous)] = {
            "hash": previous.get("source_sha256"),
            "fields": [v.get() for v in (self.unit_var, self.type_var, self.date_var, self.page_var)],
            "training_values": {k: v.get() for k, v in self.training_record_vars.items()},
            "training_course_ids": [self.training_topic_choices[i]["id"] for i in self.training_topics_list.curselection()],
            "training_employee_ids": list(self._current_training_employee_ids()),
        }

    def _review_edited(self, *_):
        if self._loading or not self._loaded_result:
            return
        if self._loaded_result.get("status") in ARCHIVED:
            return
        self._edited = True
        self._target_valid = False
        self.approve_button.configure(state="disabled")
        if self._edit_timer:
            self.root.after_cancel(self._edit_timer)
        self._edit_timer = self.root.after(140, self._update_target)

    def _update_target(self):
        item = self._selected_result()
        if not item or self._multiple_selected():
            return
        kind = self._document_type_code(self.type_var.get())
        status = item.get("status")
        archived = status in ARCHIVED
        unit = self.unit_var.get().strip()
        self._target_valid = False
        self._target_path = None
        self._primary_mode = "file"
        self.review_state.set("Unsaved" if self._edited else {
            "ready_for_review": "Ready to file", "needs_review": "Needs review"
        }.get(status, self._humanize_user_text(status)))
        self.approve_button.configure(text="Record attendance and archive" if kind == "TRAINING" else "Approve and file copy")
        for widget in (self.date_entry, self.unit_entry, self.page_box):
            widget.configure(state="disabled" if archived else "normal")
        self.type_box.configure(state="disabled" if archived else "readonly")
        self.matched_unit_var.set("Attendance record" if kind == "TRAINING" else "Verify the document")
        reasons = " · ".join(self._humanize_user_text(r) for r in item.get("reasons", ()))
        self.reason_label.configure(foreground=self.theme["warning"])
        if archived:
            self._primary_mode = "open" if status == "approved" else "restore"
            self.approve_button.configure(text="Open location" if status == "approved" else "Restore to Active")
            self.review_extras.pack_forget()
            self.save_correction_button.pack_forget()
            if status == "approved":
                self.aux_actions.pack_forget()
            self.training_record_frame.pack_forget()
            stamp = (item.get(f"{status}_at_utc") or "")[:10]
            self.matched_unit_var.set(f"{item.get('non_dot_classification_label') or self._humanize_user_text(status)}  ·  {stamp}")
            self.reason_var.set("Archived · Read only" if status == "approved" else "Restore to Active before editing.")
            path = Path(item.get("proposed_destination") or item.get(f"{status}_archived_file") or item["source_file"])
        elif not self._edited and "NO_SEARCHABLE_TEXT" in item.get("reasons", []):
            self._primary_mode = "ocr"
            self.approve_button.configure(text="Run OCR on this PDF")
            self.reason_var.set("No searchable text. Run OCR or complete the fields manually.")
            self.destination_var.set("Original preserved in Processed / OCR Originals")
            self.proposed_filename_var.set("Text recognition needed")
            self._set_review_action_state(True)
            return
        elif kind == "TRAINING":
            self.destination_var.set(f"Training  /  {self.approved.name}  /  {Path(item['source_file']).name}")
            self.proposed_filename_var.set(self.training_selection_summary_var.get())
            self.reason_var.set("Verify the date, topics and attendees against the sign-in sheet.")
            if not getattr(self, "training_topic_choices", None) or not getattr(self, "_training_all_employee_choices", None):
                self.reason_var.set("Import the roster and course rules in Training, then return to this PDF.")
            elif not self.training_record_vars["instructor"].get().strip():
                self.reason_var.set("Enter the instructor and confirm the topics and attendees.")
            self._target_valid = bool(item.get("source_sha256") and self.training_topics_list.curselection() and self._current_training_employee_ids()
                                      and self.date_var.get() and self.training_record_vars["instructor"].get().strip())
            self._set_review_action_state(True)
            return
        else:
            self.destination_var.set("Filing destination")
            self.proposed_filename_var.set("Complete the review to see the filename")
            try:
                if unit and kind != "CAL":
                    match = lookup_unit(self.database, unit)
                    if not match:
                        raise ValueError(f"Unit {unit} has no unique fleet record. Check the number or add the asset.")
                    vehicle = " ".join(str(match.get(k) or "") for k in ("year", "make", "model"))
                    self.matched_unit_var.set(f"Unit {unit}   ·   {vehicle.strip() or 'Fleet asset'}")
                if kind == "CAL" and unit:
                    self.matched_unit_var.set(f"Tool {unit}   ·   Calibration")
                candidate = apply_correction(
                    item, unit=unit, document_type=kind, controlling_date=self.date_var.get(),
                    page_suffix=self.page_var.get(), database_path=self.database,
                    unit_folders_root=self.unit_root, farm_asset_folders_root=self.farm_unit_root,
                    tool_folders_root=self.tool_root, preview=True,
                )
                path = Path(candidate["proposed_destination"])
            except Exception as error:
                self.reason_var.set(str(error) if self._edited or not reasons else reasons)
                self._set_review_action_state(True)
                return
            self._target_valid = True
            self.reason_var.set("Check the details below before filing.   Ctrl+Enter to file.")
            self.reason_label.configure(foreground=self.theme["teal"])
        if not archived and ("PDF_REQUIRES_OCR" in item.get("reasons", []) or not item.get("source_sha256")):
            self.reason_label.configure(foreground=self.theme["warning"])
            if "PDF_REQUIRES_OCR" in item.get("reasons", []):
                self.reason_var.set("Some pages have no text. Run OCR to check for additional units or dates.")
                if not self._edited:
                    self._primary_mode = "ocr"
                    self.approve_button.configure(text="Run OCR on this PDF")
            else:
                self.reason_var.set("Refresh Incoming to verify the PDF before filing.")
                self._target_valid = False
        if not archived and self._primary_mode == "file" and path.exists():
            self._primary_mode = "conflict"
            self._target_valid = False
            self.approve_button.configure(text="Review existing file")
            self.reason_label.configure(foreground=self.theme["warning"])
            self.reason_var.set("This filename is already in the binder. Check the existing file or change the page suffix.")
        self._target_path = path
        self.destination_var.set("  /  ".join(path.parent.parts[-3:]))
        self.proposed_filename_var.set(path.name)
        self._set_review_action_state(True)
