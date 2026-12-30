import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from core.private_files import atomic_write_text, ensure_private_directory, make_file_private
from domain.quotes import extract_quote_scope


@dataclass(slots=True)
class ReportArtifacts:
    csv_path: Path
    markdown_path: Path


def parse_raw_payload(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            loaded = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return dict(loaded) if isinstance(loaded, Mapping) else {}
    return {}


def quote_scope_source(row: Mapping[str, Any]) -> dict[str, Any]:
    source = parse_raw_payload(row.get("raw_payload"))
    terms = row.get("quote_terms")
    if isinstance(terms, str):
        terms = parse_raw_payload(terms) or None
    if isinstance(terms, Mapping) and "quote_terms" not in source:
        source["quote_terms"] = dict(terms)
    if row.get("price_kind") is not None and source.get("price_kind") is None:
        source["price_kind"] = row.get("price_kind")
    return source


def price_scope_label(scope: Mapping[str, Any], provider: str = "") -> str:
    tax_included = scope.get("tax_included")
    price_kind = scope.get("price_kind")
    price_basis = scope.get("price_basis")
    if tax_included is False and (
        price_kind == "starting_fare" or price_basis == "starting_fare" or provider == "airchina"
    ):
        return "每成人不含税起价" if price_basis == "per_person" else "不含税起价"
    if tax_included is False:
        return "不含税价"
    if tax_included is True and price_basis == "per_person":
        return "每成人含税价"
    if tax_included is True:
        return "含税价"
    return ""


def flat_quote_scope_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    scope = extract_quote_scope(quote_scope_source(row))
    tax_included = scope["tax_included"]
    return {
        "price_kind": scope["price_kind"] or "",
        "tax_included": "true" if tax_included is True else "false" if tax_included is False else "",
        "price_basis": scope["price_basis"] or "",
        "price_scope_label": price_scope_label(scope, provider=str(row.get("provider") or "")),
    }


def _date_columns(frame: pd.DataFrame) -> list[str]:
    return [name for name in ("departure_date", "return_date", "segment_dates") if name in frame.columns]


def _markdown_table(frame: pd.DataFrame) -> str:
    # route_key itself contains pipes. Escape only the Markdown rendering.
    return frame.map(lambda v: v.replace("|", r"\|") if isinstance(v, str) else v).to_markdown(index=False)



class PriceAnalyzer:
    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir
        ensure_private_directory(self.output_dir)

    def to_dataframe(self, snapshots: list[dict[str, Any]]) -> pd.DataFrame:
        frame = pd.DataFrame(snapshots)
        if frame.empty:
            return frame
        frame["observed_at"] = pd.to_datetime(frame["observed_at"], utc=True, format="mixed")
        frame["price"] = pd.to_numeric(frame["price"])
        return frame

    def summarize(self, frame: pd.DataFrame) -> pd.DataFrame:
        if frame.empty:
            return pd.DataFrame()

        ordered = frame.sort_values("observed_at")
        date_columns = _date_columns(ordered)
        scope_columns = [
            col for col in ("price_scope_label", "price_basis", "price_kind")
            if col in ordered.columns
        ]
        if scope_columns or date_columns:
            ordered = ordered.copy()
            for col in (*date_columns, *scope_columns):
                ordered[col] = ordered[col].fillna("").astype(str)
        group_columns = ["provider", "route_key", "currency", *date_columns]
        group_columns.extend(scope_columns)
        summary = (
            ordered.groupby(group_columns, dropna=False)
            .agg(
                min_price=("price", "min"),
                max_price=("price", "max"),
                avg_price=("price", "mean"),
                latest_price=("price", "last"),
                sample_count=("price", "count"),
            )
            .reset_index()
        )
        summary["avg_price"] = summary["avg_price"].round(2)
        return summary

    def export_csv(self, frame: pd.DataFrame, filename: str = "price_history.csv") -> Path:
        path = self.output_dir / filename
        frame.to_csv(path, index=False, encoding="utf-8-sig")
        return make_file_private(path)

    def build_markdown_report(
        self,
        frame: pd.DataFrame,
        summary: pd.DataFrame,
        filename: str = "report.md",
        title: str = "Flight Price Report",
    ) -> Path:
        path = self.output_dir / filename
        if frame.empty:
            return atomic_write_text(path, f"# {title}\n\nNo snapshots available.\n")

        scope_group = [
            col for col in ("price_scope_label", "price_basis", "price_kind")
            if col in frame.columns
        ]
        date_group = _date_columns(frame)
        has_scope = bool(scope_group)
        if scope_group or date_group:
            frame = frame.copy()
            for col in (*date_group, *scope_group):
                frame[col] = frame[col].fillna("").astype(str)
        if summary is not None and not summary.empty:
            summary = summary.copy()
            for col in (*date_group, *scope_group):
                if col in summary.columns:
                    summary[col] = summary[col].fillna("").astype(str)

        priced = frame.dropna(subset=["price"])
        if priced.empty:
            best_rows = frame.iloc[0:0].copy()
        else:
            indices = priced.groupby(
                ["route_key", "provider", "currency", *date_group, *scope_group], dropna=False
            )["price"].idxmin()
            best_rows = frame.loc[indices].sort_values(
                ["route_key", "provider", "currency", *date_group, *scope_group, "price", "observed_at"]
            )
        best_columns = ["provider", "route_key", "price", "currency", *date_group, "observed_at", *scope_group]
        lines = [f"# {title}", ""]
        if has_scope:
            lines.extend([
                "价格口径（price_scope_label）说明：不同价格口径（含税/不含税起价）分开统计，不跨口径比较最低价。",
                "",
            ])
        lines.extend([
            "## Summary",
            "",
            _markdown_table(summary),
            "",
            "## Lowest Price By Provider",
            "",
            _markdown_table(best_rows[best_columns]),
            "",
        ])
        return atomic_write_text(path, "\n".join(lines))

    def generate_report(
        self,
        snapshots: list[dict[str, Any]],
        route_key: str | None = None,
        provider: str | None = None,
    ) -> ReportArtifacts:
        frame = self.to_dataframe(snapshots)
        if route_key:
            frame = frame[frame["route_key"] == route_key] if not frame.empty else frame
        if provider:
            frame = frame[frame["provider"] == provider] if not frame.empty else frame
        summary = self.summarize(frame)
        suffix_parts = [part for part in [provider, route_key] if part]
        suffix = "_" + "_".join(part.replace("|", "_").replace(":", "_").replace("/", "_") for part in suffix_parts) if suffix_parts else ""
        csv_path = self.export_csv(frame, filename=f"price_history{suffix}.csv")
        report_title = "Flight Price Report" if not suffix_parts else f"Flight Price Report - {' | '.join(suffix_parts)}"
        markdown_path = self.build_markdown_report(
            frame,
            summary,
            filename=f"report{suffix}.md",
            title=report_title,
        )
        return ReportArtifacts(csv_path=csv_path, markdown_path=markdown_path)
