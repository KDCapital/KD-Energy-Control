"""Declaratie-export naar CSV en PDF (Nederlandse conventies)."""

from __future__ import annotations

import csv
import io
from datetime import datetime
from zoneinfo import ZoneInfo

from fpdf import FPDF

from ...config import VERSION
from ..domain import DeclarationReport, EvSession
from ..timeutil import DEFAULT_TZ

TZ = DEFAULT_TZ


def _fmt(value: float, digits: int = 2) -> str:
    return f"{value:.{digits}f}".replace(".", ",")


def _local(value: datetime | None, tz: ZoneInfo = TZ) -> str:
    if value is None:
        return ""
    return value.astimezone(tz).strftime("%d-%m-%Y %H:%M")


def declaration_to_csv(report: DeclarationReport, *, delimiter: str = ";") -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=delimiter, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow(["KD Energy Control - laaddeclaratie"])
    writer.writerow(["Periode", report.period])
    writer.writerow(["Werknemer", report.employee])
    writer.writerow(["Voertuig", report.vehicle])
    writer.writerow(["Gegenereerd", _local(report.generated_at)])
    writer.writerow([])
    writer.writerow(
        [
            "Sessie",
            "Start",
            "Eind",
            "Tag",
            "Voertuig",
            "MID-meter",
            "Beginstand (kWh)",
            "Eindstand (kWh)",
            "Energie (kWh)",
            "Net (kWh)",
            "Zon (kWh)",
            "Batterij (kWh)",
            "Energiekosten (EUR)",
            "Vaste kosten (EUR)",
            "Integrale kostprijs (EUR)",
            "Laadvergoeding (EUR)",
            "Netto (EUR)",
        ]
    )
    for session in report.sessions:
        writer.writerow(
            [
                session.session_id,
                _local(session.started_at),
                _local(session.ended_at),
                session.tag,
                session.vehicle,
                "ja" if session.cost.detail.get("mid_meter") else "nee",
                _fmt(session.start_meter_kwh or 0, 3),
                _fmt(session.end_meter_kwh or 0, 3),
                _fmt(session.energy_kwh, 3),
                _fmt(session.cost.grid_kwh, 3),
                _fmt(session.cost.solar_kwh, 3),
                _fmt(session.cost.battery_kwh, 3),
                _fmt(session.cost.energy_cost_eur),
                _fmt(session.cost.fixed_cost_eur),
                _fmt(session.cost.total_eur),
                _fmt(session.compensation_eur),
                _fmt(session.cost.net_eur),
            ]
        )
    writer.writerow([])
    writer.writerow(["Totaal kWh", _fmt(report.total_kwh, 3)])
    writer.writerow(["Integrale kostprijs", _fmt(report.integral_cost_eur)])
    writer.writerow(["Laadvergoeding", _fmt(report.compensation_eur)])
    writer.writerow(["Netto kosten", _fmt(report.net_cost_eur)])
    writer.writerow(["Vaste-kostenregel", report.fixed_cost_rule])
    writer.writerow([])
    for note in report.notes:
        writer.writerow(["Toelichting", note])
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")


def session_to_csv(session: EvSession) -> bytes:
    report = DeclarationReport(
        period=session.started_at.strftime("%Y-%m"),
        sessions=[session],
        total_kwh=session.energy_kwh,
        integral_cost_eur=session.cost.total_eur,
        compensation_eur=session.compensation_eur,
        net_cost_eur=session.cost.net_eur,
        vehicle=session.vehicle,
        fixed_cost_rule="",
    )
    return declaration_to_csv(report)


class _DeclarationPdf(FPDF):
    def header(self) -> None:
        self.set_font("Helvetica", "B", 15)
        self.set_text_color(20, 60, 90)
        self.cell(0, 10, "KD Energy Control", new_x="LMARGIN", new_y="NEXT")
        self.set_font("Helvetica", "", 10)
        self.set_text_color(90, 90, 90)
        self.cell(0, 6, "Laaddeclaratie zakelijk thuisladen", new_x="LMARGIN", new_y="NEXT")
        self.ln(2)

    def footer(self) -> None:
        self.set_y(-15)
        self.set_font("Helvetica", "", 8)
        self.set_text_color(120, 120, 120)
        self.cell(0, 5, f"KD Energy Control v{VERSION} - pagina {self.page_no()}", align="C")


def declaration_to_pdf(report: DeclarationReport) -> bytes:
    pdf = _DeclarationPdf(orientation="L", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.add_page()
    pdf.set_font("Helvetica", "", 10)
    pdf.set_text_color(30, 30, 30)
    pdf.cell(60, 7, f"Periode: {report.period}")
    pdf.cell(90, 7, f"Werknemer: {report.employee or '-'}")
    pdf.cell(0, 7, f"Voertuig: {report.vehicle or '-'}", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(60, 7, f"Gegenereerd: {_local(report.generated_at)}")
    pdf.cell(0, 7, f"Aantal sessies: {len(report.sessions)}", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)

    headers = ["Start", "Eind", "Tag", "Energie", "Net", "Zon", "Batt.", "Kostprijs", "Vergoeding", "Netto"]
    widths = [32, 32, 30, 20, 18, 18, 18, 26, 22, 24]
    pdf.set_font("Helvetica", "B", 9)
    pdf.set_fill_color(230, 238, 245)
    for header, width in zip(headers, widths, strict=True):
        pdf.cell(width, 7, header, border=1, fill=True, align="C")
    pdf.ln()
    pdf.set_font("Helvetica", "", 8)
    for session in report.sessions:
        values = [
            _local(session.started_at),
            _local(session.ended_at),
            session.tag or "-",
            _fmt(session.energy_kwh, 2),
            _fmt(session.cost.grid_kwh, 2),
            _fmt(session.cost.solar_kwh, 2),
            _fmt(session.cost.battery_kwh, 2),
            _fmt(session.cost.total_eur),
            _fmt(session.compensation_eur),
            _fmt(session.cost.net_eur),
        ]
        for value, width in zip(values, widths, strict=True):
            pdf.cell(width, 6, value, border=1, align="R" if value.replace(",", "").replace(".", "").isdigit() else "L")
        pdf.ln()
    pdf.ln(4)

    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(80, 6, f"Totaal energie: {_fmt(report.total_kwh, 2)} kWh")
    pdf.cell(80, 6, f"Integrale kostprijs: EUR {_fmt(report.integral_cost_eur)}")
    pdf.cell(0, 6, f"Laadvergoeding: EUR {_fmt(report.compensation_eur)}", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(80, 6, f"Netto kosten: EUR {_fmt(report.net_cost_eur)}")
    pdf.cell(0, 6, report.fixed_cost_rule, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)

    pdf.set_font("Helvetica", "B", 9)
    pdf.cell(0, 5, "Toelichting", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 8)
    for note in report.notes:
        pdf.multi_cell(0, 4.5, f"- {note}")
        pdf.ln(1)
    pdf.set_font("Helvetica", "", 7)
    pdf.set_text_color(110, 110, 110)
    pdf.multi_cell(
        0,
        4,
        "De integrale kostprijs volgt de Nederlandse fiscale kaders voor intermediaire kosten. "
        "Bij een zakelijke doorleveringsafspraak tegen marktprijs wordt de laadvergoeding niet op de "
        "kostprijs in mindering gebracht. Bewaar de ruwe MeterValues en MID-meterstanden bij deze "
        "declaratie.",
    )
    return bytes(pdf.output())
