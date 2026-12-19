from __future__ import annotations

from uuid import uuid4


ARCHIVED = {"approved", "duplicate", "not_dot"}


def record_key(item):
    return item.get("review_id") or item.get("source_file", "")


class ReviewModel:
    FILTER_STATUS = {
        "Ready": "ready_for_review",
        "Needs Review": "needs_review",
        "Approved": "approved",
        "Duplicates": "duplicate",
        "Not DOT": "not_dot",
        "Failed": "failed",
    }

    def __init__(self, results: list[dict] | None = None):
        self.results = list(results or [])
        for item in self.results:
            if item.get("document_type") == "TRAINING" and item.get("status") == "ready_for_review":
                item.update(status="needs_review", reasons=["TRAINING_DETAILS_REQUIRED"],
                            proposed_filename=None, proposed_destination=None, unit=None,
                            subject_type="employees", subject_id=None, asset_owner=None)

    def counts(self) -> dict[str, int]:
        return {
            "total": len(self.results),
            "ready": sum(item.get("status") == "ready_for_review" for item in self.results),
            "needs_review": sum(item.get("status") == "needs_review" for item in self.results),
            "approved": sum(item.get("status") == "approved" for item in self.results),
            "failed": sum(item.get("status") == "failed" for item in self.results),
            "duplicate": sum(item.get("status") == "duplicate" for item in self.results),
            "not_dot": sum(item.get("status") == "not_dot" for item in self.results),
        }

    def filtered(self, filter_name: str) -> list[dict]:
        if filter_name == "Active":
            return [
                item
                for item in self.results
                if item.get("status") in {"ready_for_review", "needs_review", "failed"}
            ]
        status = self.FILTER_STATUS.get(filter_name)
        if status is None:
            return list(self.results)
        return [item for item in self.results if item.get("status") == status]

    def replace(self, replacement: dict) -> None:
        for index, result in enumerate(self.results):
            if record_key(result) != record_key(replacement):
                continue
            if (result.get("status") in ARCHIVED and replacement.get("status") not in ARCHIVED
                    and not replacement.get("restored_at_utc")):
                # The scanner may reuse filenames. Keep the archived intake independently addressable.
                result["review_id"] = uuid4().hex
                continue
            self.results[index] = replacement
            return
        self.results.append(replacement)
