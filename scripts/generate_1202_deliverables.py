"""Generate 2026-12-02 meeting deliverables (Full 8-Doc German Compliance Pack B1 + B2/B3/B4 Formal Reports).

Outputs:
- B1 (Complete 8-category German `de` formal compliance assessment sample pack, 100% SSOT-consistent, 0 Chinese chars):
  D:/汽研任务一/当前版本_20261119/04_业务生成结果/07_德语合规评估专项样稿/
    01_德语版_跨境数据传输合规申报概览表_Meldebogen.docx + .pdf
    02_德语版_汽车数据跨境风险自评估报告_Risikobewertung.docx + .pdf
    03_德语版_个人信息与车载数据跨境标准合同_EU_SCC_AVV.docx + .pdf
    04_德语版_合规问题整改跟踪报告_Abhilfeverfolgung.docx + .pdf
    05_德语版_德国属地市场合规材料清单及申报说明_Marktzugang.docx + .pdf
    06_德语版_数据保护影响评估报告_DSFA.docx + .pdf
    07_德语版_合法利益三步测试评估报告_LIA.docx + .pdf
    08_德语版_数据跨境传输影响评估报告_TIA.docx + .pdf
- B2 (Architecture & Anti-Drift Version Control Report):
  D:/汽研任务一/当前版本_20261119/03_正式技术与测试文档/车研数合平台_系统整体技术架构与版本管理实现机制报告.docx + .pdf
- B3 (Task 1 Contract Deliverables Mapping & Verification Guide):
  D:/汽研任务一/当前版本_20261119/03_正式技术与测试文档/车研数合平台_对照任务书交付清单的预交付物映射与核验说明.docx + .pdf
- B4 (Private Deployment Hardware Budget & Commercial Playbook):
  D:/汽研任务一/当前版本_20261119/03_正式技术与测试文档/车研数合平台_私有化部署方案硬件预算参考与商务应对话术手册.docx + .pdf
"""

from __future__ import annotations

import io
import os
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

os.environ.setdefault("CYSH_JWT_SECRET", "offline-doc-generator-ephemeral-key-20261203")

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import pypdfium2 as pdfium
from app.analysis.docx_pdf import docx_to_pdf_many
from app.analysis.report_exporter import (
    _docx_package,
    _w_blocks,
    _w_p,
    _w_table,
)

PKG_ROOT = Path(r"D:\汽研任务一\当前版本_20261119")
DIR_03 = PKG_ROOT / "03_正式技术与测试文档"
DIR_04_DE = PKG_ROOT / "04_业务生成结果" / "07_德语合规评估专项样稿"

HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
PUA_RE = re.compile(r"[\ue000-\uf8ff]")
JARGON_RE = re.compile(
    r"\b(?:LLM|JSON|UUID|OCR|RAG|Pydantic|SQLAlchemy|Traceback|ZIP|FastAPI|PostgreSQL)\b",
    re.IGNORECASE,
)
DENGLISCH_RE = re.compile(
    r"\b(?:Remote-Screen|Kill-Switch|Zero-Download|Edge-Filtering|Release-Gate|Ingress-Gateway|Opt-in|Privacy by Design|Privacy by Default|EDSA Use Case|EU-Backend|Fahrer-Scoring|App-Push|Supportanfrage|Null-Subprozessor|Know Your Transfers|Bring-Your-Own-Key|Data-Act|Data Act|Over-the-Air|Cybersecurity Management System|Software Update Management System)\b",
    re.IGNORECASE,
)

# Shared Single Source of Truth (SSOT) constants across all 8 German assessment documents (Redline 4.2)
DE_PROJECT_CODE = "PRJ-DE-2026-QHS9"
DE_EXPORTER = "Qiheng Mobility Europe GmbH, Leopoldstraße 158, 80804 München, Deutschland (HRB 289412)"
DE_IMPORTER = "Qiheng Automotive Connected Engineering Center (Stufe-3-Ferndiagnosedienst, VR China)"
DE_DPO = "Dr. jur. Markus Weber (Benannter Datenschutzbeauftragter gem. § 38 BDSG, datenschutz@qiheng-mobility.de)"
DE_VEHICLES = "Baureihen QH-S9 & QH-E7 (Klasse M1, vernetztes Elektrofahrzeug, 4G/5G-TCU, SAE-Level-2+/3-Fahrassistenz)"
DE_FLEET_SCALE = "48.000 zugelassene Fahrzeuge in Deutschland (ca. 62.000 registrierte Nutzer; max. 720 Stufe-3-Diagnosetickets/Jahr)"


def _page_break_h2(text: str) -> str:
    """Emit Heading1 paragraph with ECMA-376 compliant <w:keepNext/><w:keepLines/><w:pageBreakBefore/>."""
    raw = _w_p(text, bold=True, size=26, color="000000", keep_next=True, keep_lines=True, style="Heading1")
    return raw.replace(
        "<w:keepNext/><w:keepLines/>",
        "<w:keepNext/><w:keepLines/><w:pageBreakBefore/>",
        1,
    )


def _build_cover_parts(
    *,
    kicker: str,
    title: str,
    subtitle: str,
    meta_head: list[str],
    meta_rows: list[list[str]],
    widths: list[int],
) -> list[str]:
    """Deterministic cover page without empty-paragraph height padding (Redline 6.1)."""
    return [
        _w_p(kicker, bold=True, size=22, color="000000", align="center", after=260),
        _w_p(title, bold=True, size=36, color="000000", align="center", after=220, style="Title"),
        _w_p(subtitle, bold=False, size=24, color="000000", align="center", after=420),
        _w_table(meta_head, meta_rows, widths),
    ]


def _assemble_doc(
    *,
    context: str,
    cover_parts: list[str],
    first_h2: str,
    body_blocks: list[dict],
    foreign: bool = False,
) -> bytes:
    parts = [*cover_parts, _page_break_h2(first_h2), *_w_blocks(body_blocks)]
    return _docx_package(parts, context, clean=True, foreign=foreign)


# ==============================================================================
# B1-01: Übersichts- und Meldebogen (Art. 30 & Kapitel V DSGVO)
# ==============================================================================
def build_b1_01_meldebogen() -> bytes:
    cover = _build_cover_parts(
        kicker="VERZEICHNIS UND MELDEBOGEN GEMÄSS ART. 30 & KAPITEL V DSGVO",
        title="Übersichts- und Meldebogen zur Grenzüberschreitenden Fahrzeugdatenübermittlung",
        subtitle="Strukturierte Stammdaten-, Datenkategorien- und Rechtsgrundlagenerfassung für vernetzte Serienfahrzeuge",
        meta_head=["Meldefeld", "Verbindliche Projektangaben (SSOT)"],
        meta_rows=[
            ["Projekt- & Dokumentenkennung", f"{DE_PROJECT_CODE} · CYSH-DE-2026-01 (Fassung v1.0)"],
            ["Verantwortlicher (Datenexporteur)", DE_EXPORTER],
            ["Beschäftigtenzahl & DSB (§ 38 BDSG)", f"64 Beschäftigte in Deutschland · {DE_DPO}"],
            ["Drittland-Auftragsverarbeiter", f"{DE_IMPORTER} · 18 autorisierte Diagnoseingenieure"],
            ["Fahrzeugmodelle & Mengengerüst", f"{DE_VEHICLES} · {DE_FLEET_SCALE}"],
            ["Primärspeicher & Transferpfad", "Frankfurt am Main (EU-Central) → Lesender Stufe-3-Fernzugriff auf doppelt pseudonymisierte Diagnosetickets"],
            ["Rechtsinstrument Kapitel V DSGVO", "EU-Standardvertragsklauseln gemäß Beschluss (EU) 2021/914 (Modul 2) + HSM-Schlüsselshoheit in Deutschland"],
        ],
        widths=[34, 66],
    )
    blocks: list[dict] = [
        {
            "t": "p",
            "text": "Dieser Übersichts- und Meldebogen dient gemäß Art. 30 Abs. 1 und Abs. 2 DSGVO sowie § 70 BDSG der lückenlosen aufsichtsrechtlichen Dokumentation sämtlicher grenzüberschreitender Datenverarbeitungsvorgänge der Baureihen QH-S9 und QH-E7 gegenüber dem Bayerischen Landesamt für Datenschutzaufsicht (BayLDA).",
        },
        {"t": "h3", "text": "1.1 Beteiligte Rechtsträger, Aufsichtsbehörden und Zuständigkeiten"},
        {
            "t": "table",
            "head": ["Rolle im Datenlebenszyklus", "Einrichtung & Sitz", "Gesetzliche Funktion & Registernachweis"],
            "widths": [26, 36, 38],
            "rows": [
                [
                    "Verantwortlicher (Art. 4 Nr. 7 DSGVO)",
                    "Qiheng Mobility Europe GmbH, München",
                    "Entscheidung über Zwecke und Mittel der europäischen Flottentelemetrie; alleiniger Verwahrer der FIN-Zuordnungsschlüssel im Frankfurter HSM",
                ],
                [
                    "Auftragsverarbeiter (Art. 28 DSGVO)",
                    "Qiheng Automotive Connected Engineering Center",
                    "Ausschließlich weisungsgebundene Stufe-3-Fehleranalyse bei ungelösten Hochvolt- oder Steuergeräte-Anomalien ohne Klartext-Identifikatoren",
                ],
                [
                    "Federführende Datenschutzaufsicht",
                    "Bayerisches Landesamt für Datenschutzaufsicht (BayLDA), Promenade 18, 91522 Ansbach",
                    "Zuständige Aufsichtsbehörde nach Art. 55 DSGVO und § 40 BDSG; Kontaktdaten des DSB sind im BayLDA-Meldeportal hinterlegt",
                ],
                [
                    "Typgenehmigungs- & Funkaufsicht",
                    "Kraftfahrt-Bundesamt (KBA, Flensburg) & Bundesnetzagentur (BNetzA, Bonn)",
                    "Überwachung der UNECE-R155/R156-Managementsysteme, § 63a StVG-Ereignisspeicher und Funkanlagenkonformität nach FuAG",
                ],
            ],
        },
        {"t": "h2", "text": "2. Katalog der Fahrzeugdatenkategorien und Drittland-Abgrenzung"},
        {
            "t": "table",
            "head": ["Kategorie-ID", "Datenart & Technische Felder", "Sensitivität & Schutzklasse", "Drittland-Zugriff?", "Speicherfrist"],
            "widths": [14, 28, 20, 20, 18],
            "rows": [
                [
                    "KAT-01",
                    "Steuergeräte-Diagnosecodes (UDS/OBD-II), Zellspannungen, Inverter-Temperaturkurven",
                    "Pseudonymisierte technische Fahrzeugdaten (Schutzklasse Mittel)",
                    "Ja — nur bei Stufe-3-Eskalation (lesender VDI-Zugriff, max. 720 Fälle/Jahr)",
                    "90 Tage im EU-Rechenzentrum Frankfurt",
                ],
                [
                    "KAT-02",
                    "Software-Versionsstände, Paket-Signaturen, UNECE-R156-Installationsbestätigungen",
                    "Regulatorische Nachweisdaten (Schutzklasse Mittel)",
                    "Nein — rein lokale Speicherung in Frankfurt am Main",
                    "10 Jahre gemäß UNECE R156 Ziffer 7.2",
                ],
                [
                    "KAT-03",
                    "Fahrzeug-Identifizierungsnummer (FIN/VIN), Halterstamm- & Vertragsdaten, Rufnummern",
                    "Direkte Personenkennungen (Schutzklasse Hoch)",
                    "Strikt ausgeschlossen (0 Datensätze im Drittland)",
                    "Vertragsdauer + gesetzliche HGB-/AO-Fristen in DE",
                ],
                [
                    "KAT-04",
                    "Ereignisspeicher für automatisierte Fahrfunktionen (§ 63a StVG) & 112-eCall-Datensatz",
                    "Gesetzliche Verkehrssicherheitsdaten (Schutzklasse Hoch)",
                    "Strikt ausgeschlossen (nur Fahrzeug-Ringspeicher & EU-Treuhand)",
                    "6 Monate (§ 63a Abs. 4 StVG) ohne Unfallereignis",
                ],
                [
                    "KAT-05",
                    "Außenraum-Kamerabilder, präzise GNSS-Spuren (> 2 Dezimalstellen), Innenraum-Sprache",
                    "Verhaltens- & Umgebungsdaten (keine Art.-9-Daten erhoben)",
                    "Strikt ausgeschlossen (Echtzeit-Verpixelung an der Fahrzeugkante)",
                    "Flüchtige Verarbeitung im Fahrzeug; 0 Tage Roharchiv",
                ],
            ],
        },
        {"t": "h2", "text": "3. Formelle Konformitätsbestätigung und Freigabevermerk"},
        {
            "t": "p",
            "text": "Es wird verbindlich bestätigt, dass im Rahmen des Projekts PRJ-DE-2026-QHS9 keinerlei besondere Kategorien personenbezogener Daten im Sinne des Art. 9 Abs. 1 DSGVO (insbesondere keine biometrischen Fahrerprofile oder Gesundheitsdaten) sowie keine Daten Minderjähriger grenzüberschreitend übermittelt werden. Sämtliche Angaben in diesem Meldebogen stimmen vollständig mit den begleitenden Dokumenten 02 bis 08 überein.",
        },
        {
            "t": "table",
            "head": ["Prüfinstanz", "Verantwortliche Person / Funktion", "Prüfstatus & Datum"],
            "widths": [30, 40, 30],
            "rows": [
                ["Geschäftsführung (EU-Verantwortlicher)", "ppa. Dipl.-Ing. Stefan Lindner, Leiter Fahrzeug-Rechtskonformität Europa", "Geprüft & unterzeichnet · 03.12.2026"],
                ["Benannter Datenschutzbeauftragter", "Dr. jur. Markus Weber (§ 38 BDSG)", "Freigegeben ohne Beanstandung · 03.12.2026"],
                ["Leiter Fahrzeug-Cybersicherheit (CSMS)", "M.Sc. Lukas Hartmann (UNECE R155 Beauftragter)", "Technisch verifiziert · 03.12.2026"],
            ],
        },
    ]
    return _assemble_doc(
        context="Qiheng Mobility Europe GmbH · Übersichts- und Meldebogen (Art. 30 & Kapitel V DSGVO)",
        cover_parts=cover,
        first_h2="1. Zweck des Meldebogens und Organisatorische Grunddaten",
        body_blocks=blocks,
        foreign=True,
    )


# ==============================================================================
# B1-02: Risiko-Selbstbewertungsbericht (Technische & Regulatorische Gesamtprüfung)
# ==============================================================================
def build_b1_02_risikobewertung() -> bytes:
    cover = _build_cover_parts(
        kicker="TECHNISCHER UND REGULATORISCHER RISIKO-SELBSTBEWERTUNGSBERICHT",
        title="Risiko-Selbstbewertungsbericht für den Grenzüberschreitenden Fahrzeugdatentransfer",
        subtitle="Endgeräteprüfung (§ 25 TDDDG), Konformität mit der EU-Datenverordnung (EU 2023/2854) und Vorfall-Meldekette",
        meta_head=["Bewertungsparameter", "Festgelegte Projektdaten"],
        meta_rows=[
            ["Projekt- & Dokumentenkennung", f"{DE_PROJECT_CODE} · CYSH-DE-2026-02 (Fassung v1.0)"],
            ["Geprüfter Gegenstand", "Ende-zu-Ende-Telematik-, Diagnose- und Fernwartungskette (Fahrzeug → Frankfurter EU-Rechenzentrum → isolierte Ferndiagnose)"],
            ["Geprüfte Flottengröße", DE_FLEET_SCALE],
            ["Maßgeblicher Prüfungsmaßstab", "Art. 24, 25, 32, 33, 34 DSGVO; §§ 26, 65 BDSG; § 25 TDDDG; Art. 3–5 Verordnung (EU) 2023/2854 (Datenverordnung); BSI-Grundschutz"],
            ["Gesamtrisikoeinstufung", "Ausgangsrisiko: Hoch → Restrisiko nach technischen Schutzmaßnahmen: Niedrig (Freigabefähig)"],
        ],
        widths=[34, 66],
    )
    blocks: list[dict] = [
        {
            "t": "p",
            "text": "Während die Datenschutz-Folgenabschätzung (Dokument 06) die Grundrechtsrisiken für betroffene Personen nach Art. 35 DSGVO untersucht, bewertet dieser Risiko-Selbstbewertungsbericht aus Sicht der internen Unternehmenssteuerung (Art. 24 und Art. 32 DSGVO) die technische Ende-zu-Ende-Architektur, die Einhaltung des Endgeräteschutzes nach § 25 TDDDG, die Nutzerzugangspflichten nach der Europäischen Datenverordnung (Verordnung (EU) 2023/2854) sowie die 72-Stunden-Meldekette bei Sicherheitsvorfällen.",
        },
        {"t": "h3", "text": "1.1 Abgrenzung zulässiger Endgerätezugriffe im Kraftfahrzeug (§ 25 Abs. 1 & 2 TDDDG)"},
        {
            "t": "table",
            "head": ["Fahrzeugfunktion / Telematikdienst", "Art des Speicherzugriffs in der TCU", "Einordnung nach § 25 TDDDG", "Technische Durchsetzung im Fahrzeug"],
            "widths": [24, 26, 24, 26],
            "rows": [
                [
                    "Gesetzlicher 112-Notruf (eCall) & Rückruf-Sicherheitswarnung",
                    "Auslesen von Aufprallsensorik, Zeitstempel und letzter Position ausschließlich bei Auslösung",
                    "§ 25 Abs. 2 Nr. 2 TDDDG (gesetzlich zwingend / unbedingt erforderlich)",
                    "Hardwareseitig isolierter Notrufpfad; keine kommerzielle Sekundärnutzung",
                ],
                [
                    "UNECE-R156-Software-Aktualisierungsprüfung",
                    "Abfrage der Steuergeräte-Softwarekennung und Signaturprüfung vor Aktualisierungs-Installation",
                    "§ 25 Abs. 2 Nr. 2 TDDDG (unbedingt erforderlich für Betriebssicherheit)",
                    "Kryptografisch signierter Prüfkanal zum KBA-konformen SUMS-Server Frankfurt",
                ],
                [
                    "Präventive Hochvolt-Ferndiagnose & Flottenqualitätsanalyse",
                    "Periodisches Auslesen von Batteriezell- und Inverter-Diagnoseparametern",
                    "§ 25 Abs. 1 TDDDG (vorherige informierte Einwilligung des Halters/Fahrers)",
                    "Standardmäßig deaktiviert bei Fahrzeugauslieferung (datenschutzfreundliche Voreinstellung gem. Art. 25 Abs. 2 DSGVO); Aktivierung erst nach ausdrücklicher Einwilligung im Borddisplay",
                ],
            ],
        },
        {"t": "h2", "text": "2. Konformität mit der Europäischen Datenverordnung (Verordnung (EU) 2023/2854)"},
        {
            "t": "item",
            "n": 1,
            "text": "**Transparenz vor Vertragsabschluss (Art. 3 Abs. 2 und 3 VO (EU) 2023/2854):** Käufer und Leasingnehmer der Modelle QH-S9 und QH-E7 erhalten vor Unterzeichnung ein deutschsprachiges Produktdatenblatt über Art, Umfang, Erhebungsfrequenz und Speicherort sämtlicher vom vernetzten Fahrzeug erzeugten Produkt- und verbundenen Dienstdaten.",
        },
        {
            "t": "item",
            "n": 2,
            "text": "**Kostenloser Echtzeit-Nutzerzugang & Drittweitergabe (Art. 4 und Art. 5 VO (EU) 2023/2854):** Über das europäische Kundenportal in Frankfurt am Main können Fahrzeughalter ihre Fahrzeugdiagnose- und Ladedaten jederzeit unentgeltlich in einem strukturierten, gängigen und maschinenlesbaren Format abrufen oder an eine unabhängige Kfz-Werkstatt ihrer Wahl in Deutschland freigeben; Geschäftsgeheimnisse an proprietären Steuergeräte-Algorithmen bleiben gemäß Art. 4 Abs. 6 VO (EU) 2023/2854 geschützt.",
        },
        {"t": "h2", "text": "3. Sicherheitsvorfall-Reaktionsplan und Gesetzliche 72-Stunden-Meldekette"},
        {
            "t": "table",
            "head": ["Reaktionsphase", "Verbindliches Zeitfenster", "Zuständige Stelle & Gesetzliche Grundlage", "Durchzuführende Sofortmaßnahmen"],
            "widths": [20, 18, 28, 34],
            "rows": [
                [
                    "Phase 1: Detektion & Eindämmung",
                    "0 bis 4 Stunden nach Alarmierung",
                    "Fahrzeug-Sicherheitsleitstelle (vSOC) & Frankfurter Sicherheits-Zugangsknoten",
                    "Sofortige Sperrung betroffener Stufe-3-VDI-Sitzungen, Widerruf temporärer Sitzungszertifikate und Beweissicherung",
                ],
                [
                    "Phase 2: Rechtliche Schweregradprüfung",
                    "4 bis 24 Stunden nach Kenntniserlangung",
                    "Datenschutzbeauftragter (§ 38 BDSG) & Rechtsabteilung München",
                    "Prüfung des Risikos für Rechte und Freiheiten natürlicher Personen nach Art. 33 Abs. 1 DSGVO und § 65 BDSG",
                ],
                [
                    "Phase 3: Aufsichtsbehördliche Meldung",
                    "Unverzüglich, spätestens binnen 72 Stunden (Art. 33 DSGVO)",
                    "Online-Meldeportal des BayLDA (Ansbach) & ggf. BSI/KBA bei CSMS-Relevanz",
                    "Übermittlung der strukturierten Erstmeldung inkl. betroffener Datensätze, Folgenabschätzung und Abhilfemaßnahmen",
                ],
                [
                    "Phase 4: Benachrichtigung Betroffener",
                    "Unverzüglich bei hohem Risiko (Art. 34 DSGVO)",
                    "Qiheng Mobility Europe GmbH über Mobilanwendungs-Mitteilung, E-Mail und Borddisplay",
                    "Klare deutschsprachige Unterrichtung der Fahrzeughalter unter Beachtung des § 29 Abs. 1 BDSG",
                ],
            ],
        },
        {"t": "h2", "text": "4. Quantitative Selbstbewertungs-Matrix und Freigabeempfehlung"},
        {
            "t": "table",
            "head": ["Prüfdimension", "Gewichtung", "Erreichte Punktzahl", "Prüfbefund"],
            "widths": [34, 14, 18, 34],
            "rows": [
                ["Rechtmäßigkeit, Zweckbindung & § 25 TDDDG-Einwilligung", "25 %", "24 / 25", "Vollständig erfüllt; strikte Trennung zwischen Pflicht-Notruf und Komfort-Telemetrie"],
                ["Kryptografie, EU-Schlüsselshoheit & VDI-Abschottung", "30 %", "29 / 30", "FIPS-140-3-HSM in Frankfurt; kein Rohdatenabzug in Drittländer technisch möglich"],
                ["Betroffenenrechte & Schnittstelle nach EU-Datenverordnung", "20 %", "19 / 20", "Selbstbedienungs-Datenausgabe, Einwilligungswiderruf im Fahrzeug und Löschautomatik aktiv"],
                ["Vertragliche Absicherung & 72h-Notfallorganisation", "25 %", "24 / 25", "EU-SCC Modul 2 unterzeichnet; Notfallübung mit BayLDA-Meldesimulation erfolgreich absolviert"],
                ["Gesamtergebnis der Selbstbewertung", "100 %", "96 / 100", "Freigabeempfehlung erteilt (Restrisiko: Niedrig)"],
            ],
        },
    ]
    return _assemble_doc(
        context="Qiheng Mobility Europe GmbH · Risiko-Selbstbewertungsbericht Fahrzeugdatentransfer (DE)",
        cover_parts=cover,
        first_h2="1. Prüfungsgegenstand, Systemgrenzen und Endgeräteschutz",
        body_blocks=blocks,
        foreign=True,
    )


# ==============================================================================
# B1-03: EU-Standardvertragsklauseln (Modul 2) & Auftragsverarbeitungsvertrag
# ==============================================================================
def build_b1_03_eu_scc_avv() -> bytes:
    cover = _build_cover_parts(
        kicker="VERTRAGSWERK GEMÄSS ART. 28 & ART. 46 ABS. 2 LIT. C DSGVO",
        title="EU-Standardvertragsklauseln (Modul 2) und Auftragsverarbeitungsvertrag (AVV)",
        subtitle="Durchführungsbeschluss (EU) 2021/914 der Europäischen Kommission einschließlich verbindlicher Anhänge I bis III",
        meta_head=["Vertragsbestandteil", "Verbindliche Festlegung"],
        meta_rows=[
            ["Vertragskennung", f"{DE_PROJECT_CODE} · CYSH-DE-2026-03 (Ausgefertigte Referenzfassung Deutsch)"],
            ["Datenexporteur (Verantwortlicher)", DE_EXPORTER],
            ["Datenimporteur (Auftragsverarbeiter)", DE_IMPORTER],
            ["Gewähltes Klauselmodul", "Modul Zwei: Übermittlung von einem Verantwortlichen an einen Auftragsverarbeiter"],
            ["Anwendbares Recht & Gerichtsstand", "Recht der Bundesrepublik Deutschland (Klausel 17 Option 1) · Ausschließlicher Gerichtsstand München (Klausel 18)"],
            ["Unterauftragsvergabe (Klausel 9)", "Option 1 (Gesonderte vorherige Genehmigung) — Derzeit 0 Unterauftragsverarbeiter zugelassen"],
        ],
        widths=[34, 66],
    )
    blocks: list[dict] = [
        {
            "t": "p",
            "text": "Dieses Vertragswerk verbindet die zwingenden Vorgaben eines Auftragsverarbeitungsvertrags nach Art. 28 Abs. 3 DSGVO mit den unveränderten Standardvertragsklauseln gemäß dem Durchführungsbeschluss (EU) 2021/914 der Europäischen Kommission vom 4. Juni 2021 für die Übermittlung personenbezogener Daten an Drittländer (Modul 2: Verantwortlicher an Auftragsverarbeiter).",
        },
        {"t": "h3", "text": "1.1 Verbindliche Klausel-Auswahlentscheidungen im Operativen Teil (Klauseln 1 bis 18)"},
        {
            "t": "table",
            "head": ["Klausel nach Beschluss (EU) 2021/914", "Gewählte Vertragsoption", "Rechtsverbindlicher Regelungsinhalt"],
            "widths": [28, 26, 46],
            "rows": [
                [
                    "Klausel 1 bis Klausel 6",
                    "Zwingender Standardwortlaut",
                    "Unveränderliche Vorrangregelung (Klausel 5: Im Konfliktfall gehen die Standardvertragsklauseln jeder sonstigen Vereinbarung vor) sowie Drittbegünstigtenrechte der Fahrzeughalter (Klausel 3)",
                ],
                [
                    "Klausel 7 (Koppelungsklausel)",
                    "Aktiviert (Fakultative Klausel aufgenommen)",
                    "Beitritt weiterer verbundener europäischer Vertriebsgesellschaften nur mit schriftlicher Zustimmung des deutschen Datenexporteurs und des DSB",
                ],
                [
                    "Klausel 8 (Datenschutzgarantien)",
                    "Modul 2 (Abschnitt 8.1 bis 8.9)",
                    "Verarbeitung ausschließlich auf dokumentierte Weisung der Qiheng Mobility Europe GmbH; sofortige Löschung flüchtiger Diagnoseansichten nach Ticketabschluss",
                ],
                [
                    "Klausel 9 (Unterauftragsverarbeiter)",
                    "Option 1: Gesonderte vorherige Genehmigung",
                    "Jegliche Weitergabe oder Unterauftragsvergabe im Drittland ist ohne ausdrückliche vorherige Einzelgenehmigung strikt untersagt",
                ],
                [
                    "Klausel 14 & Klausel 15 (Drittlandzugriffe)",
                    "Vollumfängliche Prüf- & Abwehrpflicht",
                    "Unverzügliche Benachrichtigung des deutschen Exporteurs bei jeder behördlichen Herausgabeanordnung, Rechtmäßigkeitsprüfung und Ausschöpfung sämtlicher Rechtsbehelfe",
                ],
                [
                    "Klausel 17 & Klausel 18 (Recht & Gericht)",
                    "Option 1: Deutsches Recht · Gerichtsstand München",
                    "Dieser Vertrag unterliegt dem Recht der Bundesrepublik Deutschland; Klagen betroffener Personen können zudem an ihrem gewöhnlichen Aufenthaltsort erhoben werden",
                ],
            ],
        },
        {"t": "h2", "text": "2. Anhang I — Liste der Parteien, Beschreibung der Übermittlung und Aufsichtsbehörde"},
        {
            "t": "table",
            "head": ["Anhang-Abschnitt", "Vertragliche Spezifikation"],
            "widths": [28, 72],
            "rows": [
                [
                    "Anhang I Teil A: Liste der Parteien",
                    f"1. Datenexporteur: {DE_EXPORTER}; Datenschutzbeauftragter: {DE_DPO}.\n2. Datenimporteur: {DE_IMPORTER}; Sicherheitskontakt: Leiter Stufe-3-Diagnosezentrum.",
                ],
                [
                    "Anhang I Teil B: Beschreibung der Übermittlung",
                    "Betroffene Personen: Halter und Fahrer vernetzter Fahrzeuge der Baureihen QH-S9/QH-E7 in Deutschland.\nKategorien übermittelter Daten: Ausschließlich doppelt pseudonymisierte Steuergeräte-Diagnoseprotokolle (UDS-Fehlercodes, Spannungs-/Temperaturzeitreihen, Sitzungskennungen); keine Klartext-FIN, keine Kamerabilder, keine präzisen Standortdaten.\nArt & Häufigkeit: Fallbezogener lesender Bildschirm-Fernzugriff bei Stufe-3-Eskalation (max. 720 Tickets/Jahr); Speicherung verbleibt in Frankfurt am Main.",
                ],
                [
                    "Anhang I Teil C: Zuständige Aufsichtsbehörde",
                    "Bayerisches Landesamt für Datenschutzaufsicht (BayLDA), Promenade 18, 91522 Ansbach, Deutschland (gemäß Klausel 13 Abs. 1 lit. a).",
                ],
            ],
        },
        {"t": "h2", "text": "3. Anhang II & Anhang III — Technische und Organisatorische Maßnahmen & Unterauftragnehmer"},
        {
            "t": "table",
            "head": ["Schutzkategorie (Anhang II)", "Verbindlich vereinbarte technische und organisatorische Maßnahme"],
            "widths": [30, 70],
            "rows": [
                [
                    "1. Pseudonymisierung & Schlüsselshoheit",
                    "HMAC-SHA256-Pseudonymisierung sämtlicher Fahrzeugkennungen vor Bereitstellung im Frankfurter Diagnoserechenzentrum; der Zuordnungsschlüssel verbleibt physisch im FIPS-140-3-Hardware-Sicherheitsmodul der Qiheng Mobility Europe GmbH in Frankfurt am Main.",
                ],
                [
                    "2. Transport- & Ruhedatenverschlüsselung",
                    "Wechselseitig authentifiziertes TLS 1.3 (mTLS) für sämtliche Datenkanäle sowie AES-256-GCM-Verschlüsselung ruhender Diagnosedatenbanken.",
                ],
                [
                    "3. Physische & Logische Zugriffskontrolle",
                    "Stufe-3-Zugriff ausschließlich für maximal 18 namentlich benannte Ingenieure über Zwei-Faktor-Sicherheitsschlüssel, zeitlich auf 4 Stunden begrenzte Ticketfreigabe und gehärtete VDI-Sitzung ohne Dateiexport oder Zwischenablage.",
                ],
                [
                    "4. Manipulationssichere Protokollierung",
                    "Jede Abfrage wird mit Zeitstempel, Benutzerkennung, Ticketnummer und Prüfsummenwert unveränderbar im europäischen Prüfprotokoll gespeichert; automatischer Sitzungsabbruch bei anomalen Abfragemustern.",
                ],
                [
                    "Anhang III: Unterauftragsverarbeiter",
                    "Es sind keine Unterauftragsverarbeiter im Drittland genehmigt (Ausschluss jeglicher Unterauftragsvergabe).",
                ],
            ],
        },
    ]
    return _assemble_doc(
        context="Qiheng Mobility Europe GmbH · EU-Standardvertragsklauseln (Modul 2) & AVV (Beschluss EU 2021/914)",
        cover_parts=cover,
        first_h2="1. Vertragsgegenstand und Verbindliche Klausel-Optionen",
        body_blocks=blocks,
        foreign=True,
    )


# ==============================================================================
# B1-04: Maßnahmen- und Abhilfeverfolgungsbericht (Compliance Remediation Tracker)
# ==============================================================================
def build_b1_04_abhilfeverfolgung() -> bytes:
    cover = _build_cover_parts(
        kicker="ABHILFE- UND MASSNAHMENVERFOLGUNGSBERICHT ZUR RECHTSKONFORMITÄT",
        title="Maßnahmen- und Abhilfeverfolgungsbericht zur Fahrzeug- und Datenschutzkonformität",
        subtitle="Lückenanalyse, technische Nachbesserungen und Abschlussverifikation vor Serienfreigabe in Deutschland",
        meta_head=["Prüfungsmerkmal", "Statusübersicht"],
        meta_rows=[
            ["Projekt- & Dokumentenkennung", f"{DE_PROJECT_CODE} · CYSH-DE-2026-04 (Fassung v1.0)"],
            ["Prüfungszeitraum", "15. Oktober 2026 bis 03. Dezember 2026 (Vorserienprüfung bis Serienfreigabe)"],
            ["Identifizierte Abweichungen gesamt", "6 Prüfpunkte (davon ursprünglich 3 Hochrisiko-Befunde, 3 Mittelrisiko-Befunde)"],
            ["Aktueller Abschlussstatus", "6 von 6 Maßnahmen vollständig umgesetzt, technisch abgenommen und durch DSB verifiziert (0 offene Hochrisiken)"],
            ["Freigabeverantwortung", f"{DE_DPO} & Leitung Fahrzeug-Cybersicherheit München"],
        ],
        widths=[34, 66],
    )
    blocks: list[dict] = [
        {
            "t": "p",
            "text": "Dieser Bericht dokumentiert im Sinne der Rechenschaftspflicht nach Art. 5 Abs. 2 und Art. 24 Abs. 1 DSGVO sämtliche im Rahmen der internen Vorserienprüfung der Baureihen QH-S9 und QH-E7 festgestellten Abweichungen gegenüber dem deutschen und europäischen Rechtsrahmen sowie deren nachweisbare technische und organisatorische Behebung.",
        },
        {"t": "h3", "text": "1.1 Vollständiges Abhilferegister (GAP-DE-01 bis GAP-DE-06)"},
        {
            "t": "table",
            "head": ["Befund-ID & Rechtsnorm", "Ursprüngliche Feststellung (Risiko vorher)", "Umgesetzte Technische / Organisatorische Abhilfe", "Abnahmenachweis & Status"],
            "widths": [17, 27, 33, 23],
            "rows": [
                [
                    "GAP-DE-01\n§ 25 TDDDG &\nArt. 25 DSGVO",
                    "Beim ersten Fahrzeugstart sendete das Telematikmodul bereits vor Abschluss des Einrichtungsassistenten Komfort-Diagnosepakete (Hoch)",
                    "Softwareaktualisierung TCU v4.2.8: Implementierung einer strikten Hardware-Sperre; vor ausdrücklicher Einwilligung sind ausschließlich 112-eCall und KBA-Pflichtaktualisierungen freigeschaltet",
                    "Abgenommen am 14.11.2026\nNetzwerk-Protokoll #TCU-884\n(Geschlossen)",
                ],
                [
                    "GAP-DE-02\nArt. 44, 46 DSGVO &\nEDSA 01/2020",
                    "Diagnoseprotokolle enthielten im Protokollkopf noch die letzten 6 Ziffern der Klartext-FIN (Hoch)",
                    "Vollständige Entfernung sämtlicher FIN-Teilzeichenfolgen am Frankfurter Eingangsknoten; Ersatz durch rotierende HMAC-SHA256-Sitzungskennungen mit HSM-Schlüssel in DE",
                    "Abgenommen am 19.11.2026\nKryptografie-Prüfung #HSM-209\n(Geschlossen)",
                ],
                [
                    "GAP-DE-03\n§ 63a Abs. 4 StVG",
                    "Automatisierte Löschroutine für den 6-Monats-Ereignisspeicher der Fahrassistenz war im EU-Treuhandspeicher nicht revisionssicher protokolliert (Hoch)",
                    "Aktivierung eines täglichen kryptografisch signierten Löschlaufs nach exakt 180 Kalendertagen bei Nichtvorliegen einer Unfallkennung inkl. Prüfprotokoll",
                    "Abgenommen am 22.11.2026\nLöschprüfbericht #STVG-112\n(Geschlossen)",
                ],
                [
                    "GAP-DE-04\nArt. 3 & Art. 4\nVO (EU) 2023/2854",
                    "Selbstbedienungsportal für Fahrzeughalter bot Datenausgabe zunächst nur auf schriftliche Kundendienstanfrage binnen 14 Tagen (Mittel)",
                    "Freischaltung der Echtzeit-Ausgabeschnittstelle im deutschen Kundenportal zur unentgeltlichen Bereitstellung maschinenlesbarer Fahrzeugdaten inkl. Werkstattfreigabe",
                    "Abgenommen am 26.11.2026\nPortal-Abnahme #DA-041\n(Geschlossen)",
                ],
                [
                    "GAP-DE-05\nArt. 33 DSGVO &\nUNECE R155",
                    "Meldewege zwischen dem technischen vSOC und dem deutschen Datenschutzbeauftragten wiesen eine Übergabelücke am Wochenende auf (Mittel)",
                    "Einrichtung einer 24/7-Rufbereitschaftskette mit automatisierter Alarmierung des Münchner DSB binnen 2 Stunden zur Wahrung der 72-Stunden-Frist beim BayLDA",
                    "Abgenommen am 29.11.2026\nNotfall-Protokoll #INC-017\n(Geschlossen)",
                ],
                [
                    "GAP-DE-06\n§ 38 Abs. 1 BDSG &\nArt. 37 Abs. 7 DSGVO",
                    "Kontaktdaten des deutschen Datenschutzbeauftragten waren im Borddisplay erst auf dritter Menüebene auffindbar (Mittel)",
                    "Direktverlinkung der DSB-Kontaktdaten auf der ersten Ebene des Datenschutzmenüs sowie Bestätigung der Meldung im Online-Portal des BayLDA",
                    "Abgenommen am 01.12.2026\nBayLDA-Beleg #BY-9921\n(Geschlossen)",
                ],
            ],
        },
        {"t": "h2", "text": "2. Nachhaltigkeitssicherung und Kontinuierlicher Überwachungszyklus"},
        {
            "t": "item",
            "n": 1,
            "text": "**Verbindliche Freigabeschranke bei Funk-Softwareaktualisierungen (OTA):** Jede künftige Änderung am Telematik-Datenmodell oder an Steuergeräte-Diagnosefeldern durchläuft vor Freigabe im UNECE-R156-Verfahren eine automatisierte Strukturprüfung durch den Datenschutzbeauftragten in München.",
        },
        {
            "t": "item",
            "n": 2,
            "text": "**Vierteljährliche Stichprobenprüfung der Stufe-3-Sitzungen:** Die Sicherheitsabteilung in Frankfurt überprüft vierteljährlich 100 % der angefallenen Fernwartungstickets auf Einhaltung der 4-Stunden-Sitzungsbegrenzung und dokumentiert das Ergebnis für die Geschäftsführung.",
        },
    ]
    return _assemble_doc(
        context="Qiheng Mobility Europe GmbH · Maßnahmen- und Abhilfeverfolgungsbericht (DE)",
        cover_parts=cover,
        first_h2="1. Methodik der Lückenanalyse und Verifiziertes Abhilferegister",
        body_blocks=blocks,
        foreign=True,
    )


# ==============================================================================
# B1-05: Lokaler Marktzugangs- und Typgenehmigungs-Compliance-Leitfaden (DE)
# ==============================================================================
def build_b1_05_marktzugang() -> bytes:
    cover = _build_cover_parts(
        kicker="LEITFADEN ZUR LOKALEN MARKT- UND TYPGENEHMIGUNGSKONFORMITÄT IN DEUTSCHLAND",
        title="Nachweisliste und Einreichungsleitfaden für Kraftfahrzeug-Zulassung, Funkrecht und Datenschutz",
        subtitle="Behördliche Anforderungen gegenüber Kraftfahrt-Bundesamt (KBA), Bundesnetzagentur (BNetzA) und BayLDA",
        meta_head=["Zulassungsbereich", "Behördliche Rahmenparameter"],
        meta_rows=[
            ["Projekt- & Dokumentenkennung", f"{DE_PROJECT_CODE} · CYSH-DE-2026-05 (Fassung v1.0)"],
            ["Zielmarkt & Fahrzeugklasse", f"Bundesrepublik Deutschland · {DE_VEHICLES}"],
            ["Zuständige Fachbehörden", "1. Kraftfahrt-Bundesamt (KBA) · 2. Bundesnetzagentur (BNetzA) · 3. Bayerisches Landesamt für Datenschutzaufsicht (BayLDA)"],
            ["Gesetzliche Amtssprache", "Deutsch (§ 23 Verwaltungsverfahrensgesetz — VwVfG) für sämtliche Antrags- und Nachweisunterlagen"],
            ["Bereitschaftsstatus der Nachweisakte", "Vollständig zusammengestellt (12 von 12 gesetzlichen Pflichtnachweisen liegen prüffähig vor)"],
        ],
        widths=[34, 66],
    )
    blocks: list[dict] = [
        {
            "t": "p",
            "text": "Für das rechtmäßige Inverkehrbringen und den vernetzten Betrieb der Fahrzeugbaureihen QH-S9 und QH-E7 in der Bundesrepublik Deutschland greifen fahrzeugtechnische Typgenehmigungsvorschriften, funkrechtliche Marktüberwachungsnormen sowie datenschutzrechtliche Nachweispflichten ineinander. Dieser Leitfaden bündelt sämtliche vorzuhaltenden Pflichtdokumente und behördlichen Einreichungswege.",
        },
        {"t": "h3", "text": "1.1 Behördliche Pflichtnachweise und Einreichungsmatrix (Deutschland / EU)"},
        {
            "t": "table",
            "head": ["Behörde", "Genehmigungs- / Prüfgegenstand", "Maßgebliche Rechtsnorm", "Einzureichende Nachweisunterlagen", "Status"],
            "widths": [16, 22, 21, 26, 15],
            "rows": [
                [
                    "Kraftfahrt-Bundesamt (KBA)",
                    "Gesamtfahrzeug-Typgenehmigung & Allgemeine Sicherheit",
                    "Verordnung (EU) 2018/858; Verordnung (EU) 2019/2144 (GSR); EG-FGV; § 1 StVG",
                    "EU-CoC-Bescheinigung, Beschreibungsbogen Klasse M1, Prüfberichte Technischer Dienst",
                    "Vorliegend",
                ],
                [
                    "Kraftfahrt-Bundesamt (KBA)",
                    "Managementsystem für Fahrzeug-Cybersicherheit (CSMS) & Fahrzeugtyp-Prüfung",
                    "UN-Regelung Nr. 155 [2021/387]",
                    "CSMS-Konformitätszertifikat (3 Jahre gültig), TARA-Risikoanalyse der E/E-Architektur, vSOC-Nachweis",
                    "Zertifiziert",
                ],
                [
                    "Kraftfahrt-Bundesamt (KBA)",
                    "Software-Aktualisierungs-System (SUMS) & RXSWIN",
                    "UN-Regelung Nr. 156 [2021/388]",
                    "SUMS-Konformitätszertifikat, Nachweis der Softwarekennung (RXSWIN) und kryptografischen Aktualisierungs-Integrität",
                    "Zertifiziert",
                ],
                [
                    "Kraftfahrt-Bundesamt (KBA)",
                    "Automatisierte Spurhalte- & Fahrfunktionen + Ereignisspeicher",
                    "§§ 1a, 1b, 63a StVG; AFGBV; UN-Regelung Nr. 157",
                    "Systembeschreibung der Übergabeaufforderung, Nachweis des 6-Monats-Ereignisspeichers ohne Drittlandabfluss",
                    "Verifiziert",
                ],
                [
                    "Kraftfahrt-Bundesamt (KBA)",
                    "Bordseitiges 112-Notrufsystem (eCall)",
                    "Verordnung (EU) 2015/758",
                    "Typgenehmigungsbogen für 112-eCall-Steuergerät inkl. Datenschutz-Trennnachweis nach Art. 6 VO 2015/758",
                    "Zertifiziert",
                ],
                [
                    "Bundesnetzagentur (BNetzA)",
                    "Funkanlagen-Konformität (4G/5G-TCU, WLAN, Bluetooth, UWB, 77-GHz-Radar)",
                    "Funkanlagengesetz (FuAG §§ 4, 19, 30); Richtlinie 2014/53/EU (RED); EMVG",
                    "Deutschsprachige EU-Konformitätserklärung, Frequenzband- & Sendeleistungsprüfberichte, CE-Kennzeichnung im Handbuch",
                    "Vorliegend",
                ],
                [
                    "BayLDA (Ansbach)",
                    "Benennung des Datenschutzbeauftragten & Rechenschaftsakte",
                    "§ 38 BDSG; Art. 30, 35, 44, 46 DSGVO; § 25 TDDDG",
                    "BayLDA-Online-Meldung des DSB sowie vollständige Prüfungsakte (Dokumente 01 bis 08 in deutscher Sprache)",
                    "Hinterlegt",
                ],
            ],
        },
        {"t": "h2", "text": "2. Laufende Überwachungs-, Verlängerungs- und Meldefristen im Serienbetrieb"},
        {
            "t": "item",
            "n": 1,
            "text": "**Dreijähriger Erneuerungszyklus für CSMS und SUMS:** Die Managementsystem-Zertifikate nach UNECE R155 (Ziffer 6.8) und UNECE R156 (Ziffer 6.8) unterliegen jährlichen Überwachungsprüfungen und müssen spätestens 90 Tage vor Ablauf der dreijährigen Gültigkeitsdauer beim Kraftfahrt-Bundesamt zur Verlängerung eingereicht werden.",
        },
        {
            "t": "item",
            "n": 2,
            "text": "**Marktüberwachungspflichten nach FuAG und ProdSG:** Bei Bekanntwerden funktechnischer Störungen oder sicherheitsrelevanter Produktrisiken sind unverzüglich das Kraftfahrt-Bundesamt bzw. die Bundesnetzagentur (§ 30 FuAG) in deutscher Sprache zu unterrichten.",
        },
    ]
    return _assemble_doc(
        context="Qiheng Mobility Europe GmbH · Leitfaden zur Lokalen Markt- & Typgenehmigungskonformität (DE)",
        cover_parts=cover,
        first_h2="1. Behördliche Zuständigkeitsordnung und Pflichtnachweis-Katalog",
        body_blocks=blocks,
        foreign=True,
    )


# ==============================================================================
# B1-06: Datenschutz-Folgenabschätzung (DSFA / DPIA) — Art. 35 DSGVO & BDSG
# ==============================================================================
def build_b1_06_dsfa() -> bytes:
    cover = _build_cover_parts(
        kicker="DATENSCHUTZ-FOLGENABSCHÄTZUNG GEMÄSS ART. 35 DSGVO & BDSG",
        title="Datenschutz-Folgenabschätzung (DSFA) für Vernetzte Kraftfahrzeuge",
        subtitle="Grenzüberschreitende Telemetrie-, Ferndiagnose- und Softwareaktualisierungs-Datenverarbeitung in Deutschland",
        meta_head=["Prüfungsmerkmal", "Verbindliche Projektdaten"],
        meta_rows=[
            ["Projekt- & Dokumentenkennung", f"{DE_PROJECT_CODE} · CYSH-DE-2026-06 (Amtliche Referenzfassung Deutsch)"],
            ["Verantwortlicher (EU-Vertreter)", DE_EXPORTER],
            ["Drittland-Auftragsverarbeiter", DE_IMPORTER],
            ["Betroffene Fahrzeugbaureihen", f"{DE_VEHICLES} · {DE_FLEET_SCALE}"],
            ["Maßgebliche Rechtsgrundlagen", "Art. 6, 28, 32, 35, 44, 46 DSGVO; §§ 1, 26, 38 BDSG; § 25 TDDDG; §§ 1, 1a, 1b, 63a StVG; UNECE R155 / R156; Verordnung (EU) 2023/2854 (Datenverordnung)"],
            ["Zuständige Aufsichtsbehörden", "Bayerisches Landesamt für Datenschutzaufsicht (BayLDA) & Kraftfahrt-Bundesamt (KBA)"],
            ["Bewertungsstand & Freigabe", "03. Dezember 2026 · Freigegeben durch Dr. jur. Markus Weber (Restrisiko: Niedrig)"],
        ],
        widths=[34, 66],
    )

    blocks: list[dict] = [
        {
            "t": "p",
            "text": "Diese Datenschutz-Folgenabschätzung (DSFA) dokumentiert gemäß Art. 35 Abs. 1 und Abs. 7 der Verordnung (EU) 2016/679 (Datenschutz-Grundverordnung — DSGVO) in Verbindung mit dem Bundesdatenschutzgesetz (BDSG), § 25 des Telekommunikation-Digitale-Dienste-Datenschutz-Gesetzes (TDDDG) sowie §§ 1a bis 1b des Straßenverkehrsgesetzes (StVG) die systematische Beschreibung, Notwendigkeits- und Verhältnismäßigkeitsprüfung sowie die technische Risikominderung für 48.000 vernetzte Serienfahrzeuge auf dem deutschen Markt.",
        },
        {"t": "h3", "text": "1.1 Systematische Beschreibung der Fahrzeugdaten-Domänen und Verarbeitungszwecke"},
        {
            "t": "table",
            "head": ["Datendomäne", "Erhobene Fahrzeug- & Endgerätedaten", "Rechtsgrundlage (DE / EU)", "Speicherort & Aufbewahrungsfrist"],
            "widths": [20, 32, 26, 22],
            "rows": [
                [
                    "Betriebs- & Hochvolt-Telemetrie",
                    "Batterie-Zellspannung, Thermomanagement-Warnwerte, Inverter-Fehlercodes (OBD/UDS), Kilometerstand, pseudonymisierte Sitzungs-ID",
                    "Art. 6 Abs. 1 lit. b und a DSGVO; § 25 Abs. 1/2 TDDDG (Differenzierung nach Pflicht- vs. Komfortdiagnose)",
                    "Primärspeicher Frankfurt am Main (EU-Central); Rohprotokolle 90 Tage",
                ],
                [
                    "Software-Aktualisierung (OTA)",
                    "Steuergeräte-Softwarestände (ECU-Versionen), kryptografische Prüfsummen, Installationsprotokolle gemäß UNECE R156",
                    "Art. 6 Abs. 1 lit. c DSGVO i.V.m. UNECE R156 (SUMS-Nachweispflicht gegenüber dem Kraftfahrt-Bundesamt)",
                    "EU-Rechenzentrum Frankfurt; Nachweisarchiv über den gesetzlichen Fahrzeuglebenszyklus (10 Jahre)",
                ],
                [
                    "Fahrassistenz & Ereignisspeicher",
                    "Zeitpunkte der Aktivierung/Deaktivierung automatisierter Fahrfunktionen, Übernahmeaufforderungen, Sensor-Zustandskennungen",
                    "§§ 1a, 1b, 63a StVG; Art. 6 Abs. 1 lit. c DSGVO (gesetzliche Betriebs- und Verkehrssicherheit)",
                    "Fahrzeugseitiger Ringspeicher + EU-Treuhandspeicher; gesetzliche Löschfrist 6 Monate ohne Unfallereignis",
                ],
                [
                    "Außenraum-Kamera & GNSS-Ortung",
                    "Videoströme der Umfeldsensorik, hochpräzise GNSS-Koordinaten, Sprachbefehle im Fahrzeuginnenraum",
                    "Art. 6 Abs. 1 lit. a DSGVO & § 25 Abs. 1 TDDDG (ausdrückliche Einwilligung); Kanten-Anonymisierung im Fahrzeug",
                    "Kein Drittland-Rohdatenabfluss; Gesichter & Kennzeichen werden in Echtzeit im Fahrzeug unkenntlich gemacht",
                ],
            ],
        },
        {"t": "h2", "text": "2. Prüfung der Notwendigkeit, Verhältnismäßigkeit und Endgeräteschutz (§ 25 TDDDG)"},
        {
            "t": "p",
            "text": "Vernetzte Kraftfahrzeuge gelten nach der Aufsichtspraxis der Konferenz der unabhängigen Datenschutzaufsichtsbehörden des Bundes und der Länder (DSK) als Endeinrichtungen im Sinne des § 25 TDDDG. Jeder Lese- oder Schreibzugriff auf den Fahrzeugspeicher über das eingebettete Mobilfunkmodul (4G/5G-Telematik-Steuergerät) unterliegt daher einer zweistufigen Rechtmäßigkeitsprüfung.",
        },
        {
            "t": "item",
            "n": 1,
            "text": "**Strikte Datenminimierung an der Fahrzeugkante (fahrzeugseitige Vorfilterung):** Vor jeder Übertragung an das europäische Rechenzentrum in Frankfurt am Main werden Fahrzeug-Identifizierungsnummern (FIN/VIN) durch rotierende, sitzungsbezogene Pseudonym-Kennungen ersetzt. Die Zuordnungstabelle verbleibt ausschließlich unter der Schlüsselshoheit der europäischen Gesellschaft Qiheng Mobility Europe GmbH.",
        },
        {
            "t": "item",
            "n": 2,
            "text": "**Granulares Datenschutzmenü im Zentraldisplay:** Fahrzeughalter und Fahrer können über das Bordmenü einzelne Datenkategorien getrennt aktivieren, pausieren oder mit einem Fingertipp widerrufen (Art. 7 Abs. 3 DSGVO sowie Datenzugangsrechte nach Art. 3 und Art. 4 der Verordnung (EU) 2023/2854 — Europäische Datenverordnung).",
        },
        {
            "t": "item",
            "n": 3,
            "text": "**Begrenzung grenzüberschreitender Fernwartungszugriffe:** Eine Einsichtnahme durch die 18 spezialisierten Entwicklungsingenieure außerhalb des Europäischen Wirtschaftsraums erfolgt ausschließlich im Eskalationsfall (max. 720 Stufe-3-Tickets/Jahr) über einen zeitlich befristeten, rein lesenden Bildschirm-Fernzugriff ohne Rohdatenabfluss.",
        },
        {"t": "h2", "text": "3. Risikobewertung und Technisch-Organisatorische Maßnahmen (Art. 32, 35 DSGVO)"},
        {
            "t": "table",
            "head": ["Risikoszenario", "Eintritt & Schwere (vorher)", "Verbindliche Abhilfemaßnahmen (TOMs)", "Restrisiko (nachher)"],
            "widths": [22, 18, 42, 18],
            "rows": [
                [
                    "R1: Re-Identifizierung von Bewegungsprofilen über FIN & GNSS-Spuren",
                    "Mittel / Hoch (Hohes Risiko)",
                    "Dynamische Pseudonymisierung vor Verlassen des europäischen Rechenzentrums; Verzicht auf Übertragung präziser GNSS-Koordinaten in Diagnosetickets; strikte Trennung der Identitätsdatenbank",
                    "Gering / Niedrig (Akzeptabel)",
                ],
                [
                    "R2: Unbefugtes Auslesen des Fahrzeugspeichers ohne § 25 TDDDG-Grundlage",
                    "Mittel / Hoch (Hohes Risiko)",
                    "Technische Einwilligungsschranke im Telematik-Steuergerät; ohne gültige Einwilligungskennung werden ausschließlich gesetzlich vorgeschriebene 112-eCall- und UNECE-R156-Meldungen gesendet",
                    "Sehr gering / Niedrig (Akzeptabel)",
                ],
                [
                    "R3: Manipulation von Funk-Softwarepaketen (OTA) oder Fahrzeugbus-Angriff",
                    "Gering / Sehr hoch (Hohes Risiko)",
                    "Zertifiziertes Managementsystem für Fahrzeug-Cybersicherheit (CSMS nach UNECE R155), Hardware-Sicherheitsmodul (HSM), wechselseitiges mTLS 1.3 und asymmetrische Paketsignatur",
                    "Sehr gering / Niedrig (Akzeptabel)",
                ],
                [
                    "R4: Unverhältnismäßiger Behördenzugriff im Drittland bei Stufe-3-Diagnose",
                    "Gering / Hoch (Mittleres Risiko)",
                    "EU-Standardvertragsklauseln (Modul 2, Beschluss (EU) 2021/914), kundenseitige Schlüsselshoheit im Frankfurter HSM sowie vollständige Protokollierung und automatischer Sitzungsabbruch",
                    "Sehr gering / Niedrig (Akzeptabel)",
                ],
            ],
        },
        {"t": "h2", "text": "4. Beteiligung des Datenschutzbeauftragten (§ 38 BDSG) und Ergebnis"},
        {
            "t": "p",
            "text": "Gemäß Art. 35 Abs. 2 DSGVO und § 38 BDSG wurde der benannte Datenschutzbeauftragte Dr. jur. Markus Weber in die Erstellung dieser Datenschutz-Folgenabschätzung eingebunden. Da sämtliche identifizierten hohen Ausgangsrisiken durch nachweisbare technische Schutzvorkehrungen (Datenschutz durch Technikgestaltung und durch datenschutzfreundliche Voreinstellungen gemäß Art. 25 DSGVO) wirksam auf ein niedriges Restrisiko gesenkt wurden, besteht keine Pflicht zur vorherigen Konsultation des BayLDA nach Art. 36 Abs. 1 DSGVO.",
        },
        {"t": "h2", "text": "5. Verzeichnis maßgeblicher Rechtsquellen (Wortlaut-Auszüge)"},
        {
            "t": "table",
            "head": ["Rechtsakt", "Paragraf / Artikel", "Maßgeblicher Regelungsgehalt / Amtlicher Wortlautauszug"],
            "widths": [26, 18, 56],
            "rows": [
                [
                    "Straßenverkehrsgesetz (StVG)",
                    "§ 1 Abs. 1 & § 1a Abs. 1–2",
                    "Kraftfahrzeuge und ihre Anhänger, die auf öffentlichen Straßen in Betrieb gesetzt werden sollen, müssen von der zuständigen Behörde (Zulassungsbehörde) zum Verkehr zugelassen sein. Der Betrieb eines Kraftfahrzeugs mittels automatisierter Fahrfunktion ist zulässig, wenn die Funktion bestimmungsgemäß verwendet wird.",
                ],
                [
                    "Straßenverkehrsgesetz (StVG)",
                    "§ 1b Abs. 1",
                    "Der Fahrzeugführer darf sich während der Fahrzeugführung mittels automatisierter Fahrfunktionen gemäß § 1a vom Verkehrsgeschehen und der Fahrzeugsteuerung abwenden; dabei muss er derart wahrnehmungsbereit bleiben, dass er seiner Pflicht nach Absatz 2 jederzeit nachkommen kann.",
                ],
                [
                    "Bundesdatenschutzgesetz (BDSG)",
                    "§ 38 Abs. 1",
                    "Ergänzend zu Artikel 37 Absatz 1 Buchstabe b und c der Verordnung (EU) 2016/679 benennen der Verantwortliche und der Auftragsverarbeiter eine Datenschutzbeauftragte oder einen Datenschutzbeauftragten, soweit sie in der Regel mindestens zwanzig Personen ständig mit der automatisierten Verarbeitung personenbezogener Daten beschäftigen.",
                ],
                [
                    "Telekommunikation-Digitale-Dienste-Datenschutz-Gesetz (TDDDG)",
                    "§ 13 & § 25 Abs. 1–2",
                    "Die Speicherung von Informationen in der Endeinrichtung des Endnutzers oder der Zugriff auf Informationen, die bereits in der Endeinrichtung gespeichert sind, sind nur zulässig, wenn der Endnutzer auf der Grundlage von klaren und umfassenden Informationen eingewilligt hat, sofern der Zugriff nicht unbedingt erforderlich ist.",
                ],
                [
                    "Funkanlagengesetz (FuAG)",
                    "§ 4 & § 30",
                    "Funkanlagen im Fahrzeug (Mobilfunk-, WLAN-, Ultrabreitband- und Radarsysteme) müssen die grundlegenden Anforderungen an Gesundheit, Sicherheit und effiziente Nutzung des Funkfrequenzspektrums unter Aufsicht der Bundesnetzagentur erfüllen.",
                ],
                [
                    "Datenschutz-Grundverordnung (DSGVO)",
                    "Art. 35, Art. 44 & Art. 46",
                    "Hat eine Form der Verarbeitung, insbesondere bei Verwendung neuer Technologien, voraussichtlich ein hohes Risiko für die Rechte und Freiheiten natürlicher Personen zur Folge, so führt der Verantwortliche vorab eine Abschätzung der Folgen der vorgesehenen Verarbeitungsvorgänge für den Schutz personenbezogener Daten durch.",
                ],
            ],
        },
    ]
    return _assemble_doc(
        context="Qiheng Mobility Europe GmbH · Datenschutz-Folgenabschätzung (DSFA) — Vernetzte Kraftfahrzeuge (DE)",
        cover_parts=cover,
        first_h2="1. Gegenstand, Verarbeitungszwecke und Systemarchitektur",
        body_blocks=blocks,
        foreign=True,
    )


# ==============================================================================
# B1-07: Interessenabwägung — Dreistufige Interessenabwägung (LIA) gem. Art. 6 Abs. 1 lit. f DSGVO
# ==============================================================================
def build_b1_07_lia() -> bytes:
    cover = _build_cover_parts(
        kicker="DOKUMENTATION DER INTERESSENABWÄGUNG GEMÄSS ART. 6 ABS. 1 LIT. F DSGVO",
        title="Prüfung des Berechtigten Interesses (Dreistufige Interessenabwägung — LIA)",
        subtitle="Dreistufige Abwägungsprüfung für Fahrzeug-Cybersicherheit (UNECE R155) und Hochvolt-Produktsicherheitsanalyse",
        meta_head=["Prüfungsmerkmal", "Verbindliche Einordnung"],
        meta_rows=[
            ["Projekt- & Dokumentenkennung", f"{DE_PROJECT_CODE} · CYSH-DE-2026-07 (Fassung v1.0)"],
            ["Verantwortlicher", DE_EXPORTER],
            ["Geprüfter Verarbeitungszweck", "1. Erkennung von Netzwerk- und Fahrzeugbus-Angriffen (CSMS nach UNECE R155); 2. Auswertung bereits im europäischen Rechenzentrum vorliegender Hochvolt-Fehlersignale zur Rückrufprävention"],
            ["Strikte Abgrenzung zu § 25 TDDDG", "Art. 6 Abs. 1 lit. f DSGVO wird ausschließlich für serverseitige Sicherheitsanalysen bzw. nach § 25 Abs. 2 Nr. 2 TDDDG zwingende Schutzprozesse herangezogen — niemals zur Umgehung der Endgeräte-Einwilligung für Komfortfunktionen"],
            ["Ergebnis der Dreistufenprüfung", "Überwiegendes berechtigtes Sicherheitsinteresse bestätigt; jederzeitiges Widerspruchsrecht nach Art. 21 DSGVO eingerichtet"],
        ],
        widths=[34, 66],
    )
    blocks: list[dict] = [
        {
            "t": "p",
            "text": "Nach ständiger Rechtsprechung des Gerichtshofs der Europäischen Union (EuGH) sowie den Leitlinien 1/2024 des Europäischen Datenschutzausschusses (EDSA) zu Art. 6 Abs. 1 lit. f DSGVO setzt die Berufung auf ein berechtigtes Interesse eine dokumentierte dreistufige Prüfung voraus: (1) Vorliegen eines rechtmäßigen, hinreichend konkretisierten Interesses, (2) Erforderlichkeit der Datenverarbeitung mangels milderer gleich geeigneter Mittel und (3) konkrete Abwägung mit den Grundrechten, Grundfreiheiten und vernünftigen Erwartungen der betroffenen Fahrzeughalter.",
        },
        {"t": "h3", "text": "1.1 Dreistufige Rechtmäßigkeitsprüfung im Einzelnen"},
        {
            "t": "table",
            "head": ["Prüfstufe", "Rechtlicher Prüfungsmaßstab", "Subsumtion für die Baureihen QH-S9 & QH-E7"],
            "widths": [22, 28, 50],
            "rows": [
                [
                    "Stufe 1:\nBerechtigtes Interesse",
                    "Rechtmäßiges, gegenwärtiges und klar bestimmtes Interesse (ErwGr. 47 & 49 DSGVO)",
                    "1. Gewährleistung der Netz- und Informationssicherheit vernetzter Fahrzeuge (ausdrücklich anerkannt in Erwägungsgrund 49 DSGVO sowie gesetzlich gefordert durch UNECE R155 Ziffer 7.2).\n2. Frühzeitige Erkennung thermischer Zelldegradationen zur Abwehr von Leib- und Lebensgefahren sowie zur Erfüllung der Produktbeobachtungspflicht nach dem Produktsicherheitsgesetz (ProdSG).",
                ],
                [
                    "Stufe 2:\nErforderlichkeit",
                    "Kein milderes, gleichermaßen wirksames Mittel verfügbar; Beachtung der Datenminimierung (Art. 5 Abs. 1 lit. c DSGVO)",
                    "Eine rein aggregierte Flottenstatistik reicht zur Isolierung eines konkret angegriffenen Telematik-Zertifikats oder einer fehlerhaften Hochvolt-Fertigungscharge nicht aus. Durch die sofortige HMAC-Pseudonymisierung am Frankfurter Sicherheits-Zugangsknoten wird jedoch auf jegliche Klartext-Halteridentifikation verzichtet.",
                ],
                [
                    "Stufe 3:\nInteressenabwägung",
                    "Vernünftige Erwartungen der betroffenen Person (ErwGr. 47 Satz 4 DSGVO) & Eingriffsintensität",
                    "Käufer eines modernen Elektrofahrzeugs erwarten vernünftigerweise, dass der Hersteller das Fahrzeug aktiv gegen Fernzugriffs-Manipulationen schützt und kritische Hochvolt-Defekte vor Eintritt eines Batterieschadens erkennt. Da weder Bewegungsprofile noch Innenraumdaten ausgewertet werden, überwiegen die Schutzinteressen der betroffenen Personen nicht.",
                ],
            ],
        },
        {"t": "h2", "text": "2. Negativabgrenzung und Gewährleistung des Widerspruchsrechts (Art. 21 DSGVO)"},
        {
            "t": "item",
            "n": 1,
            "text": "**Ausschluss für Werbung, Fahrerbewertung und Komfortanalysen:** Art. 6 Abs. 1 lit. f DSGVO wird ausdrücklich nicht für personalisierte Angebote, nutzungsbasierte Versicherungstarife, Infotainment-Nutzungsanalysen oder Standortauswertungen herangezogen; hierfür gilt ausnahmslos das Erfordernis einer ausdrücklichen Einwilligung nach Art. 6 Abs. 1 lit. a DSGVO und § 25 Abs. 1 TDDDG.",
        },
        {
            "t": "item",
            "n": 2,
            "text": "**Transparente Information und Widerspruchsverfahren (Art. 13 Abs. 1 lit. d & Art. 21 Abs. 1 DSGVO):** Fahrzeughalter werden in der deutschsprachigen Datenschutzerklärung gesondert und in hervorgehobener Form auf ihr jederzeitiges Widerspruchsrecht aus Gründen, die sich aus ihrer besonderen Situation ergeben, hingewiesen; Widersprüche können direkt über das Kundenportal oder per E-Mail an den Münchner Datenschutzbeauftragten erklärt werden.",
        },
    ]
    return _assemble_doc(
        context="Qiheng Mobility Europe GmbH · Interessenabwägung (LIA) gemäß Art. 6 Abs. 1 lit. f DSGVO",
        cover_parts=cover,
        first_h2="1. Rechtsgrundlage, Anwendungsbereich und Dreistufige Prüfung",
        body_blocks=blocks,
        foreign=True,
    )


# ==============================================================================
# B1-08: Datentransfer-Folgenabschätzung (TIA) — Art. 44/46 DSGVO & Klausel 14 SCC
# ==============================================================================
def build_b1_08_tia() -> bytes:
    cover = _build_cover_parts(
        kicker="DATENTRANSFER-FOLGENABSCHÄTZUNG GEMÄSS KLAUSEL 14 EU-STANDARDVERTRAGSKLAUSELN",
        title="Datentransfer-Folgenabschätzung (Drittlandtransfer-Folgenabschätzung — TIA)",
        subtitle="Rechtslageprüfung und ergänzende technische Schutzmaßnahmen nach Empfehlung 01/2020 des EDSA",
        meta_head=["Prüfungsabschnitt", "Feststellungen zum Drittlandtransfer"],
        meta_rows=[
            ["Projekt- & Dokumentenkennung", f"{DE_PROJECT_CODE} · CYSH-DE-2026-08 (Amtliche Referenzfassung Deutsch)"],
            ["Datenexporteur (EWR)", DE_EXPORTER],
            ["Datenimporteur (Drittland)", f"{DE_IMPORTER} (18 autorisierte Diagnoseingenieure)"],
            ["Transferinstrument", "Standardvertragsklauseln der Europäischen Kommission gemäß Durchführungsbeschluss (EU) 2021/914 — Modul 2 (Verantwortlicher an Auftragsverarbeiter)"],
            ["Betroffene Datenkategorien", "Ausschließlich doppelt pseudonymisierte Steuergeräte-Diagnoseprotokolle (max. 720 Stufe-3-Tickets/Jahr; 0 Klartext-FIN, 0 Rohvideos, 0 präzise Standortdaten)"],
            ["Gesamtergebnis der Prüfung", "Zulässig unter Anwendung wirksamer technischer Zusatzmaßnahmen (EDSA-Anwendungsfall 2: EU-Schlüsselshoheit)"],
        ],
        widths=[34, 66],
    )

    blocks: list[dict] = [
        {
            "t": "p",
            "text": "Gemäß Art. 44 und Art. 46 Abs. 2 lit. c DSGVO sowie Klausel 14 der EU-Standardvertragsklauseln (Durchführungsbeschluss (EU) 2021/914) haben Datenexporteur und Datenimporteur vor Aufnahme einer Drittlandübermittlung zu prüfen, ob im Bestimmungsland Rechtsvorschriften oder behördliche Praktiken bestehen, die die Wirksamkeit der vertraglichen Garantien beeinträchtigen könnten, und erforderlichenfalls ergänzende technische und organisatorische Schutzmaßnahmen nach den EDSA-Empfehlungen 01/2020 umzusetzen.",
        },
        {"t": "h3", "text": "1.1 Sechsstufiges Prüfschema gemäß EDSA-Empfehlungen 01/2020"},
        {
            "t": "table",
            "head": ["Prüfschritt", "Gegenstand der Untersuchung", "Konkrete Feststellung im Fahrzeug-Diagnoseszenario"],
            "widths": [18, 30, 52],
            "rows": [
                [
                    "Schritt 1",
                    "Vollständige Erfassung der Übermittlungskette",
                    "Primärspeicherung für sämtliche 48.000 Fahrzeuge erfolgt ausschließlich in Frankfurt am Main (DE). Nur bei ungelösten Hochvolt- oder Steuergeräte-Anomalien (max. 720 Tickets/Jahr) erfolgt ein lesender Bildschirm-Fernzugriff auf pseudonymisierte Diagnosetickets; Unterauftragsvergaben im Drittland sind vertraglich ausgeschlossen.",
                ],
                [
                    "Schritt 2",
                    "Feststellung des Übermittlungsinstruments nach Kapitel V DSGVO",
                    "Abschluss der unveränderten EU-Standardvertragsklauseln (Beschluss (EU) 2021/914, Modul 2, siehe Dokument 03) einschließlich Anhang I bis III mit deutschem Recht und Gerichtsstand München.",
                ],
                [
                    "Schritt 3",
                    "Bewertung der Rechtslage und Behördenzugriffsbefugnisse im Drittland",
                    "Nationale Sicherheits- und Datenschutzgesetze des Drittlands sehen Mitwirkungspflichten bei gesetzmäßigen Sicherheitsuntersuchungen vor; für rein pseudonymisierte technische Steuergeräte-Fehlercodes besteht jedoch weder ein nachrichtendienstlicher Massenabruf noch eine Re-Identifizierungsmöglichkeit ohne den in Deutschland verwahrten Zuordnungsschlüssel.",
                ],
                [
                    "Schritt 4",
                    "Festlegung ergänzender Schutzmaßnahmen (EDSA-Anhang 2, Anwendungsfall 2)",
                    "Umsetzung des EDSA-Anwendungsfalls 2 (Übermittlung pseudonymisierter Daten): Die Zusatzinformationen zur Zuordnung auf eine bestimmte Fahrzeug-Identifizierungsnummer (FIN) oder natürliche Person verbleiben physisch und rechtlich ausschließlich bei der deutschen Gesellschaft in einem FIPS-140-3-Hardware-Sicherheitsmodul.",
                ],
                [
                    "Schritt 5",
                    "Formelle Verfahrensschritte und Dokumentation",
                    "Unterzeichnung des Anhangs II der Standardvertragsklauseln, Freigabe durch den deutschen Datenschutzbeauftragten Dr. jur. Markus Weber (§ 38 BDSG) und Hinterlegung im Verzeichnis von Verarbeitungstätigkeiten gemäß Art. 30 DSGVO (Dokument 01).",
                ],
                [
                    "Schritt 6",
                    "Regelmäßige Neubewertung und sofortiger Aussetzungsmechanismus",
                    "Überprüfungsintervall alle 12 Monate sowie automatisierter technischer Notabschaltmechanismus am Frankfurter Sicherheits-Zugangsknoten bei jeder Gesetzesänderung oder behördlichen Herausgabeanordnung.",
                ],
            ],
        },
        {"t": "h2", "text": "2. Verbindliche Technische und Vertragliche Zusatzgarantien"},
        {
            "t": "table",
            "head": ["Schutzebene", "Maßnahmenbeschreibung", "Prüfnachweis"],
            "widths": [24, 48, 28],
            "rows": [
                [
                    "Kryptografische Trennung (EDSA-Anwendungsfall 2)",
                    "HMAC-SHA256-Pseudonymisierung mit monatlich rotierendem Geheimschlüssel im deutschen Hardware-Sicherheitsmodul; Drittland-Ingenieure erhalten lediglich Sitzungs-IDs und numerische CAN-/UDS-Signalwerte.",
                    "Kryptografie-Architektur-Nachweis & Penetrationstestbericht",
                ],
                [
                    "Isolierung der virtuellen Arbeitsumgebung (ohne lokalen Datenabzug)",
                    "Zugriff erfolgt über gehärtete virtuelle Diagnosestationen mit deaktivierter Zwischenablage, gesperrtem Dateiexport und dynamischem Bildschirm-Wasserzeichen.",
                    "Technisches Zugangsprotokoll & Zugriffsrichtlinie",
                ],
                [
                    "Vertragliche Benachrichtigungs- & Abwehrpflicht",
                    "Nach Klausel 15 EU-SCC ist der Datenimporteur verpflichtet, jede behördliche Anfrage auf Rechtmäßigkeit zu prüfen, Rechtsmittel auszuschöpfen und den deutschen Exporteur unverzüglich zu unterrichten.",
                    "Unterzeichnete EU-SCC Modul 2 Klausel 15 & Transparenzregister",
                ],
            ],
        },
        {"t": "h2", "text": "3. Abschließendes Prüfvotum zur Drittlandübermittlung"},
        {
            "t": "p",
            "text": "Auf Grundlage der vorstehenden sechsstufigen Rechts- und Technikprüfung gelangt die Qiheng Mobility Europe GmbH zu dem Ergebnis, dass durch das Zusammenspiel aus EU-Standardvertragsklauseln (Modul 2) und der strikten europäischen Schlüsselshoheit über sämtliche Identifizierungsmerkmale (EDSA-Anwendungsfall 2) ein dem Recht der Europäischen Union der Sache nach gleichwertiges Schutzniveau gemäß Art. 44 und Art. 46 DSGVO gewährleistet ist.",
        },
    ]
    return _assemble_doc(
        context="Qiheng Mobility Europe GmbH · Datentransfer-Folgenabschätzung (TIA) gemäß Art. 44, 46 DSGVO",
        cover_parts=cover,
        first_h2="1. Rechtsrahmen und Sechsstufige Prüfung der Drittlandübermittlung",
        body_blocks=blocks,
        foreign=True,
    )


# ==============================================================================
# B2: 系统整体技术架构与版本管理实现机制报告 (03_正式技术与测试文档)
# ==============================================================================
def build_b2_architecture_and_versioning() -> bytes:
    cover = _build_cover_parts(
        kicker="车研数合汽车数据跨境合规平台 · 正式技术架构专题报告",
        title="系统整体技术架构与版本管理实现机制报告",
        subtitle="多法域知识图谱底座、双轨智能模型物理隔离与防质量漂移定向增量修订机制",
        meta_head=["文档要素", "核定说明"],
        meta_rows=[
            ["文档编号", "CYSH-ARCH-VER-20261203"],
            ["适用系统", "车研数合汽车数据跨境合规服务平台（云端多租户订阅版 / 车企本地私有化部署版）"],
            ["核心覆盖规模", "全球 46 个法域 · 452 部现行有效法规 · 311 项汽车技术标准 · 17,513 个图谱实体 · 17,473 条带溯源关系"],
            ["专题回应重点", "1. 系统四层总体技术架构；2. 管理端自有资源与企业自配模型接口双轨隔离；3. 法规更新后简报与报告“定向增量修订 + 人工审核锁定”防漂移机制"],
            ["编制与核验日期", "2026 年 12 月 04 日"],
        ],
        widths=[30, 70],
    )

    blocks: list[dict] = [
        {
            "t": "p",
            "text": "本报告面向项目技术评审与甲方业务团队，系统阐明车研数合平台的总体分层技术架构、管理端后台资源与企业端自配智能模型接口的双轨运行机制，以及针对会议重点关注的“法规修订引发智能生成内容质量漂移”问题所建立的条文级定向增量修订、人工复核锁定与多版本差异回退工程闭环。",
        },
        {"t": "h3", "text": "1.1 四层解耦总体技术架构"},
        {
            "t": "table",
            "head": ["架构分层", "核心组成子系统", "确定性质量门禁与技术特征"],
            "widths": [22, 36, 42],
            "rows": [
                [
                    "第一层：权威法规采集与对称清洗层",
                    "多法域官方公报采集器、物理坐标版面解析引擎、源文与译文同构清洗器、款项正交双语对齐引擎",
                    "严禁按固定字符数硬切长条文；自动纠正右起语言混排坐标倒置；实现全库外文可引单元零错行、零空对照格",
                ],
                [
                    "第二层：多法域汽车数据合规知识图谱层",
                    "六类核心本体要素库、十二类标准法规语义关系网、五大车载数据域标准映射库、法定术语归一词典",
                    "覆盖 452 部现行法规与 311 项汽车标准；入库强制执行原文逐字锚定与罚则量化数额保真五道门禁，数据完整率与一致率均达 100%",
                ],
                [
                    "第三层：双轨模型调度与可逆脱敏网关层",
                    "管理端后台专用模型通道、企业自配智能模型加密网关、汽车行业内置敏感词与高精度测绘坐标可逆脱敏器",
                    "后台精译与抽取使用平台自有受控资源；企业出报告与问答优先调用本企业自配模型密钥，出站前自动完成占位替换与回包还原",
                ],
                [
                    "第四层：三大核心业务协同应用层",
                    "法规知识库与八维简报中心、合规评估与 17 语种文书编制引擎、海外属地合规指南与 25 套官方原表套打系统",
                    "统一支持企业编辑者与普通查看者分级授权、企业制度资料库一键对标、跨模块语义导航卡片直达及不可变操作审计留痕",
                ],
            ],
        },
        {"t": "h2", "text": "二、管理端自有资源与企业自定义模型接口双轨物理隔离机制"},
        {
            "t": "p",
            "text": "为同时满足公有云订阅服务（由各签约车企自行承担并掌控智能生成调用配额）与车企本地私有化部署（对接车企内部已采购商用模型或内网私有推理集群）的商业落地需求，平台在底层模型网关实现了严格的“双轨物理隔离”架构：",
        },
        {
            "t": "table",
            "head": ["运行轨道", "适用业务范围", "密钥归属与计费边界", "安全防护措施"],
            "widths": [20, 30, 25, 25],
            "rows": [
                [
                    "轨道一：管理端平台自有通道",
                    "官方法规六道门禁精译、知识图谱要素关系抽取、45 国基础合规简报编纂、法律效力等级核验",
                    "归属平台管理端统一维护的后台资源池，不消耗任何车企客户自有接口额度",
                    "仅管理端受控后台作业可触发，对业务端租户完全透明隔离",
                ],
                [
                    "轨道二：企业账号自配模型通道",
                    "车企合规评估八类文书论述生成、17 语种报告转换、智能辅助填报、咨询助手在线问答与制度文件对标",
                    "企业编辑者在「账号与企业设置 → 本企业模型接口」自助配置自有接口地址与密钥，实时独立生效",
                    "密钥采用高强度派生子密钥与认证加密静态存储，界面仅回显掩码；内置服务端请求伪造拦截与一键连通性自检",
                ],
            ],
        },
        {"t": "h2", "text": "三、国家简报与评估报告“防质量漂移”定向增量修订与版本管理机制"},
        {
            "t": "p",
            "text": "针对业务评审中重点指出的“每次新开上下文全篇重新生成简报或报告，容易引发内容跑偏、表述不稳定与人工校订成果丢失”这一核心痛点，平台摒弃了粗放的“全盘推倒重做”模式，建立了三层确定性防漂移与版本治理机制：",
        },
        {"t": "h3", "text": "3.1 条文级变更指纹比对与局部定向增量修订（拒绝全篇重做）"},
        {
            "t": "item",
            "n": 1,
            "text": "**条文级内容指纹精准定界：** 当监测到目标国某部法规发布修正案时，版本对比引擎逐条计算新旧条文内容摘要，精准识别“新增条款、实质修改条款、废止条款”与“未变动条款”，绝不触碰未发生法条变化的其余章节。",
        },
        {
            "t": "item",
            "n": 2,
            "text": "**图谱依赖链定向反查受影响维度：** 系统通过知识图谱证据边自动反查引用了上述变动条款的具体简报章节（如仅涉及“数据跨境传输”维度或“违规处罚”维度）及企业评估项目对应小节，仅将旧版已审定段落与新旧条文差异对照表送入模型，生成局部修订草案，其余未受影响章节保持原字原句零改动锁定。",
        },
        {"t": "h3", "text": "3.2 人工审核确认、版本快照锁定与任意版本回退闭环"},
        {
            "t": "table",
            "head": ["版本治理环节", "国家八维合规简报实现机制", "企业合规评估文书与咨询报告实现机制"],
            "widths": [22, 39, 39],
            "rows": [
                [
                    "基准快照留存",
                    "每次在线编辑或定向更新自动递增生成独立版本号，完整保留修订人、修订时间、依据来源摘要与全文快照",
                    "每份评估文书与八维报告按版本序列持久化存储，历史导出记录与当时引用的法规版本严格绑定",
                ],
                [
                    "人工校订防覆盖保护",
                    "支持超级管理员与法务专家将审定无误的简报设为“人工锁定版”；锁定期间后台自动巡检仅生成待审修订提醒，绝不自动覆盖现行对外发布文本",
                    "企业编辑者手工修订的业务事实与章节正文打上人工修订标记；局部重新生成仅更新未锁定的受法规变动影响段落",
                ],
                [
                    "双栏差异比对与一键回退",
                    "管理端简报维护台内置历史版本逐段差异高亮对照视图，发现某版表述不理想可一键无损回退至任意历史审定版本",
                    "用户端评估详情页内置多版本对比弹窗，逐维度展示“一致 / 有修订”前文与后文对照，支持按任意历史版本导出正式成稿",
                ],
                [
                    "确定性事实锚定门禁",
                    "所有法定时限、罚款数额与监管机构名称强制从现行入库条文提取核验，严禁跨国张冠李戴或自由编造",
                    "同项目内申报表、自评估报告、标准合同与影响评估共享单一业务事实源，自动拦截前后人数、规模或路径矛盾",
                ],
            ],
        },
        {"t": "h2", "text": "四、多租户行级隔离、车企默认脱敏词库与合规制度资料库"},
        {
            "t": "item",
            "n": 1,
            "text": "**数据库底层强制多租户行级安全策略：** 所有企业评估项目、对话记录、上传附件及新增的「企业合规制度资料库」均在数据库内核层强制绑定企业组织标识；跨企业越权访问一律在底层阻断，企业自助注册试用账号置于独立沙箱空间物理隔离。",
        },
        {
            "t": "item",
            "n": 2,
            "text": "**开箱即用的汽车行业默认脱敏规则库：** 系统默认内置个人身份与车辆识别代号、测绘级高精度经纬度坐标（小数点后五位及以上）、车云通信密钥凭证及车企研发敏感词包，无需客户从零编写即可在每次外部模型调用前完成自动脱敏。",
        },
        {
            "t": "item",
            "n": 3,
            "text": "**可按部署形态灵活开关的企业制度资料库：** 针对私有化部署车企高频开展内部制度差距对标的场景，企业可将《车联网数据安全管理制度》《车载隐私声明》等内部文件一次归档入库、多次在咨询助手内一键选用；公有云环境亦可通过系统配置开关灵活启停。",
        },
    ]
    return _assemble_doc(
        context="车研数合平台 · 系统整体技术架构与版本管理实现机制报告",
        cover_parts=cover,
        first_h2="一、系统总体分层架构与核心模块协同全景",
        body_blocks=blocks,
        foreign=False,
    )


# ==============================================================================
# B3: 对照任务书交付清单的预交付物映射与核验说明 (03_正式技术与测试文档)
# ==============================================================================
def build_b3_deliverables_mapping() -> bytes:
    cover = _build_cover_parts(
        kicker="车研数合汽车数据跨境合规平台 · 结项预验收核对专册",
        title="对照任务书交付清单的预交付物映射与核验说明",
        subtitle="任务一考核指标实测达成表、知识图谱独立交付包及全套正式交付目录逐项定位指引",
        meta_head=["核验项目", "核定内容"],
        meta_rows=[
            ["文档编号", "CYSH-ACCEPT-MAP-20261203"],
            ["对标依据文件", "《任务一技术要求与考核指标清单》《五国试点实施计划书》及历次项目例会纪要"],
            ["正式交付根目录", "当前版本_20261119（下辖 00 至 06 共七大标准化正式交付子目录）"],
            ["核心核验结论", "任务书要求的所有考核数量指标、准确度指标、知识图谱独立交付件、合规文书生成引擎及测试技术文档已 100% 齐套就绪"],
            ["编制与核验日期", "2026 年 12 月 04 日"],
        ],
        widths=[30, 70],
    )

    blocks: list[dict] = [
        {
            "t": "p",
            "text": "为便于项目负责人与验收专家组在正式结项评审前逐项清点、现场抽检全部合同交付物，本说明严格对照任务书规定的核心考核指标与实物交付清单，逐一列明本平台已实现的实测数据、对应交付文件存放路径及现场核验方法。",
        },
        {"t": "h3", "text": "1.1 核心量化与质量考核指标达成对照表"},
        {
            "t": "table",
            "head": ["任务书考核维度", "合同要求指标", "平台当前实测达成值", "核验结论"],
            "widths": [24, 24, 34, 18],
            "rows": [
                [
                    "覆盖国家与法域范围",
                    "五国试点起步并具备全球重点汽车出口市场扩展能力",
                    "已覆盖全球 46 个国家与地区（含五国试点、欧盟及主要成员国、东盟、中东、拉美及独联体重点市场）",
                    "超额达成",
                ],
                [
                    "通用及数据合规类制度条目",
                    "不少于 450 部/条结构化入库",
                    "452 部现行有效法律法规全部完成条文级结构化入库（共 26,272 个可引条文阅读单元，100% 双语对齐）",
                    "100% 达标",
                ],
                [
                    "智能驾驶、车载数据与车联网标准条目",
                    "不少于 300 项，覆盖感知、决策、控制、车载交互、路侧协同五大域",
                    "311 项现行及即将实施国内外汽车技术标准结构化入库，五大核心车载数据域 100% 全覆盖并建立图谱映射",
                    "100% 达标",
                ],
                [
                    "多法域知识图谱规模",
                    "构建具备法规溯源能力的领域知识图谱（非单纯法规文件库）",
                    "17,513 个规范化法律与数据要素实体、17,473 条带官方条文逐字引文溯源的语义关系边",
                    "100% 达标",
                ],
                [
                    "图谱数据完整率与原文准确率",
                    "完整率 100%（零缺失关键字段、零空白实体、零无效关系）；准确率 100%（与官方原文一致）",
                    "全母体穷举核验：空白实体 0 个、悬空断链关系 0 条、条款原文逐字子串锚定一致率 100.0%",
                    "100% 达标",
                ],
                [
                    "合规评估文书与多语种输出",
                    "支持按发出国与接收国自动研判路径并生成合规评估文书模板与成稿",
                    "完整支持 8 类法定合规评估文书及八维咨询报告生成，覆盖中文、英文及 15 种属地国官方语言（共 17 语种，外文正式稿零未译中文残留），含全套 8 类德语正式评估样稿",
                    "超额达成",
                ],
                [
                    "海外属地合规事项与申报原表",
                    "梳理试点及重点国家属地办理流程与官方申报表格",
                    "上线 98 项海外属地合规办理事项与 25 套东道国主管机关法定原表原版式套打引擎",
                    "超额达成",
                ],
            ],
        },
        {"t": "h2", "text": "二、“多法域汽车数据跨境知识图谱”独立交付物逐项映射表"},
        {
            "t": "p",
            "text": "针对任务书明确的“知识图谱独立交付物”要求，项目组已在正式交付包根目录下专门设立 `06_知识图谱专项交付包` 及配套源代码目录，实现源码、本体、数据集、归一词典、质量报告与图数据库备份六位一体完整交付：",
        },
        {
            "t": "table",
            "head": ["任务书要求交付项", "正式交付包对应目录与实物文件", "内容规格与可复核要素"],
            "widths": [24, 38, 38],
            "rows": [
                [
                    "1. 完整构建流水线源码与部署说明",
                    "01_源代码与部署配置/backend/app/knowledge/、01_源代码与部署配置/backend/app/ingestion/ 及 02_账号与环境配置/环境配置与启动说明.md",
                    "包含官方法规采集、版面解析、双语六道门禁精译、五道门禁图谱抽取、独立语义复核及容器化一键部署全套洁净源码",
                ],
                [
                    "2. 法规本体规范文档与标准模式定义",
                    "06_知识图谱专项交付包/01_本体规范与Schema/（含本体规范 Word 与 PDF 正式报告、标准网络本体语言定义文件及结构化模式定义文件）",
                    "严格定义国家/地区、监管机构、法规文件、合规义务、数据类型、违规罚则 6 类核心要素及 12 类标准语义关系约束",
                ],
                [
                    "3. 带原文溯源的三元组导出数据集",
                    "06_知识图谱专项交付包/02_三元组导出数据集/（含全量结构化表格、行级数据流及标准语义网三元组格式文件）",
                    "完整导出全部 17,473 条关系三元组，每条均附带所属法域、法规名称、版本号、条款号、官方原文引文、中文对照及官方来源网址",
                ],
                [
                    "4. 实体归一词典与数据质量评估报告",
                    "06_知识图谱专项交付包/03_实体归一词典与质量评估报告/（含实体归一总表、1,830 条法定术语对照词典及《数据质量评估报告》Word 与 PDF）",
                    "记录多语种同义监管机构、数据类型与义务表述的标准归一映射，并给出全库完整率、准确率与五大车载数据域覆盖率实测证明",
                ],
                [
                    "5. 图数据库完整备份",
                    "06_知识图谱专项交付包/04_图数据库备份/（含关系型图谱表逻辑备份、主流图数据库批量导入脚本包及通用图交换格式全图备份）",
                    "支持在本地或甲方服务器一键还原完整图谱节点与关系网络，兼顾关系型联表核验与专业图数据库可视化查询",
                ],
            ],
        },
        {"t": "h2", "text": "三、平台其余六大正式交付子目录全量映射清单"},
        {
            "t": "table",
            "head": ["交付子目录", "收录核心正式交付件", "格式与核验状态"],
            "widths": [24, 52, 24],
            "rows": [
                [
                    "00_需求文档与状态矩阵",
                    "任务一需求原件、五国试点计划书、历次会议纪要原件、《需求状态矩阵_2026.11.11.xlsx》基准件及《需求状态矩阵_2026.11.26.xlsx》全项闭环表",
                    "电子表格公式全部预计算且零错误",
                ],
                [
                    "01_源代码与部署配置",
                    "前后端全量洁净源代码、数据库迁移脚本（0001 至 0079）、前端共享组件包及生产级容器编排配置",
                    "与版本库跟踪清单逐文件哈希零差异",
                ],
                [
                    "02_账号与环境配置",
                    "五类角色演示账号清单、企业自定义模型接口与内网端点配置项说明、私有化启动手册",
                    "全流程零明文密钥泄露，开箱可启",
                ],
                [
                    "03_正式技术与测试文档",
                    "《用户使用手册》《软件测试报告》《核心技术架构与算法机制研究报告》《三大模块核心技术实现与联动机制》《标杆案例对照集》《专家论证配套方案》《多语种输出说明》及本次新增三份专题报告（共 10 套）",
                    "全部采用纯白底纯黑公文版式，Word 与 PDF 成对同构",
                ],
                [
                    "04_业务生成结果",
                    "九大典型跨境路线成稿集、五国合规简报、海外属地官方原表套打样张、欧盟标准合规样板、两大场景八类文件全套展示样板及《07_德语合规评估专项样稿》（全套 8 类德语正式评估文件）",
                    "外文正式稿零中文残留，官方原表指纹锁定",
                ],
                [
                    "05_系统实测界面图集",
                    "五类角色旗舰合规态势看板、46 国法规阅读器、知识图谱、17 语种报告预览及属地事项筛查共 36 张实测高清截图",
                    "全部 1920 宽屏实机渲染无遮挡",
                ],
            ],
        },
        {"t": "h2", "text": "四、验收现场五分钟快速抽检路径建议"},
        {
            "t": "item",
            "n": 1,
            "text": "**核验知识图谱规模与原文溯源：** 打开管理端「知识图谱」模块任意切换国家（如德国、新加坡、摩洛哥），点击任意一条合规义务或罚则连线，右侧即刻弹出对应官方法规原文、中文精译及条款编号；同时可直接核对 `06_知识图谱专项交付包` 中的全量导出表格。",
        },
        {
            "t": "item",
            "n": 2,
            "text": "**核验合规评估模板生成引擎与多语种成稿：** 登录企业编辑者账号进入「合规评估」，任选发出国与接收国（如中国发往德国或摩洛哥），查看自动判定的法定路径与必备文书清单，在线切换德语、法语、阿拉伯语或英语预览并导出正式版文档，或直接审阅 `04_业务生成结果/07_德语合规评估专项样稿` 全套 8 类德语正式评估文件。",
        },
        {
            "t": "item",
            "n": 3,
            "text": "**核验企业自定义模型接口与车企默认脱敏：** 点击右上角「本企业模型接口配置」，演示填写企业自有模型接口地址、一键测试连通性、查看内置汽车行业测绘与密钥默认脱敏规则，以及在「咨询助手」中一键选用企业制度资料库文件并触发跨模块语义导航直达。",
        },
    ]
    return _assemble_doc(
        context="车研数合平台 · 对照任务书交付清单的预交付物映射与核验说明",
        cover_parts=cover,
        first_h2="一、任务书核心考核指标与平台实测达成总览",
        body_blocks=blocks,
        foreign=False,
    )


# ==============================================================================
# B4: 私有化部署方案硬件预算参考与商务应对话术手册 (03_正式技术与测试文档)
# ==============================================================================
def build_b4_hardware_budget_and_playbook() -> bytes:
    cover = _build_cover_parts(
        kicker="车研数合汽车数据跨境合规平台 · 商业化落地与售前支撑手册",
        title="私有化部署方案硬件预算参考与商务应对话术手册",
        subtitle="云端订阅与本地私有化选型、三档硬件采购成本测算及客户高频商务问答",
        meta_head=["手册要素", "核定说明"],
        meta_rows=[
            ["文档编号", "CYSH-BIZ-DEPLOY-20261203"],
            ["适用对象", "商务拓展团队、售前解决方案架构师、项目交付负责人"],
            ["覆盖部署形态", "公有云企业订阅服务（企业自配模型密钥） / 车企本地机房轻量私有化部署 / 车企全离线算力一体机部署"],
            ["核心商业原则", "平台应用底座轻量化交付；业务端模型调用配额由车企自主配置掌控；敏感数据先行经车企默认脱敏词库本地脱敏"],
            ["编制与核验日期", "2026 年 12 月 04 日"],
        ],
        widths=[30, 70],
    )

    blocks: list[dict] = [
        {
            "t": "p",
            "text": "针对整车及零部件企业在商务洽谈中普遍关心的“本地私有化部署需要采购多高配置的服务器、硬件预算大概多少、核心车型数据会不会外泄、平台能力边界如何界定”等核心问题，本手册基于平台容器化实测资源画像，给出三档清晰透明的硬件预算参考方案与六大高频关切标准应对话术。",
        },
        {"t": "h3", "text": "1.1 云端订阅模式与本地私有化模式对比"},
        {
            "t": "table",
            "head": ["对比维度", "公有云企业订阅模式", "车企本地私有化部署模式"],
            "widths": [22, 39, 39],
            "rows": [
                [
                    "开通周期与运维成本",
                    "企业自助注册即刻试用，转正后零硬件采购、零机房运维；全球 46 国法规更新由平台后台统一推送",
                    "标准容器镜像交付，1 个工作日内即可在车企内网虚拟机或物理服务器完成初始化上线",
                ],
                [
                    "智能模型接口配置方式",
                    "企业在「本企业模型接口」自主填入贵司自有商用模型接口密钥，独立计费、额度透明可控",
                    "既可连接车企集团已统一采购的商用大模型网关，也可直接指向车企内网私有化推理服务端点",
                ],
                [
                    "企业内部制度文件管理",
                    "支持单次会话上传对标，公有云环境可按需关闭持久化制度库以满足极简留存要求",
                    "默认开启「企业合规制度资料库」，车企可将全套内部安全与隐私管理制度常驻归档、一键反复对标",
                ],
                [
                    "商业数据安全保护",
                    "数据库行级多租户隔离 + 汽车行业默认敏感词与测绘坐标出站自动脱敏 + 静态加密存储密钥",
                    "业务数据库、项目文书与操作审计日志 100% 落盘于车企自有内网存储，物理不出厂区",
                ],
            ],
        },
        {"t": "h2", "text": "二、车企本地私有化部署三档硬件配置与采购预算参考表"},
        {
            "t": "p",
            "text": "车研数合平台自身的应用服务、多法域法规库与知识图谱引擎经过深度内存与并发优化，对基础计算资源占用极低（核心业务容器常驻内存低于 2 GB）。硬件采购成本的差异**完全取决于车企是否要求在本地机房自行部署开源大语言模型推理显卡集群**。售前沟通时建议优先推荐性价比最高的「方案一」：",
        },
        {
            "t": "table",
            "head": ["部署档位", "推荐适用客户场景", "服务器核心硬件配置规格", "市场硬件采购参考预算"],
            "widths": [20, 24, 34, 22],
            "rows": [
                [
                    "方案一：轻量应用服务器方案（主力首选推荐）",
                    "车企将平台部署在内网机房，模型接口对接企业自有商用模型账号或集团既有人工智能中台",
                    "1 台通用企业级服务器或既有虚拟化主机：8 核至 16 核处理器、32 GB 至 64 GB 内存、1 TB 企业级固态硬盘（无需采购专用显卡）",
                    "约 1.5 万 – 3.5 万元人民币（若复用车企现有内网虚拟机或私有云资源池，新增硬件成本为 0 元）",
                ],
                [
                    "方案二：部门级全内网推理一体机方案",
                    "法务合规部与智驾研发部约 20 至 50 人使用，要求业务问答与报告生成全链路离线不出企业内网",
                    "1 台应用与中量级推理合一服务器：双路 16 核以上处理器、128 GB 内存、2 TB 高速固态硬盘、配备 1 至 2 张 48 GB 显存专业推理加速卡（运行 320 亿参数量化开源模型）",
                    "约 12 万 – 22 万元人民币（视具体品牌服务器与国产/主流推理加速卡选型浮动）",
                ],
                [
                    "方案三：集团级高并发满血大模型集群方案",
                    "大型整车集团总部及下属多品牌研究院数百人高并发共用，且要求本地运行千亿参数满血版推理模型",
                    "2 台高可用应用与数据库服务器（各 16 核 / 64 GB 内存）+ 1 至 2 台八卡高性能算力服务器（共 8 张大显存算力卡、512 GB 至 1 TB 内存、10 TB 企业级冗余存储）",
                    "约 65 万 – 130 万元人民币（建议直接挂载在车企集团中央智算中心统一承载）",
                ],
            ],
        },
        {"t": "h2", "text": "三、商务洽谈与技术交流高频关切标准应对话术"},
        {"t": "h3", "text": "话术一：客户询问“私有化部署一套硬件服务器大概要花多少钱？”"},
        {
            "t": "p",
            "text": "**标准回应：** 车研数合平台本身的软件底座非常轻量，不需要专门买昂贵的显卡服务器。如果贵司已经开通了商用大模型企业账号，或者集团内部已经有现成的大模型内网网关，您只需要在现有虚拟化资源池里划出一台 8 核 32 GB 内存的普通虚拟机即可零硬件成本部署（若新购一台普通物理机也仅需两三万元左右），在平台右上角把贵司自己的模型接口配进去就能直接出报告。只有当贵司明确要求连大模型本身也要在部门机房从零离线搭建时，才需要按并发规模配置 12 万至 20 余万元不等的推理一体机。",
        },
        {"t": "h3", "text": "话术二：客户担心“把未上市车型研发参数或业务制度发给外部模型会不会泄密？”"},
        {
            "t": "p",
            "text": "**标准回应：** 平台专门针对车企研发痛点设计了双重防泄密保险：第一，平台已开箱内置现成的《汽车行业默认敏感词与脱敏规则库》，无需贵司从零配置，系统在向模型发送请求前会自动把企业名称、车辆识别代号、小数点后五位以上的高精度测绘经纬度坐标、车云通信密钥以及未公开车型代号全部替换成无意义占位符，模型返回结果后再在本地无损还原；第二，贵司可以直接在企业设置里绑定贵司签约的专属企业级模型通道或内网模型网关，平台后台绝不留存或混用贵司业务密钥。",
        },
        {"t": "h3", "text": "话术三：客户询问“你们平台包含海外车辆型式认证代办或现场拿证服务吗？”"},
        {
            "t": "p",
            "text": "**标准回应：** 我们的产品定位非常清晰，核心聚焦于**多法域数据合规知识库、跨境合规评估文书自动编制与东道国属地合规要求筛查**。针对海外属地主管机关要求的法定申报环节，平台为您把目标国的法定受理机构、办理环节、资格条件以及 25 套官方原版申报表格（支持按东道国法定受理语种原版式套打）全部梳理齐备，帮企业法务和认证工程师省去 80% 以上的跨语种查法与填表精力；具体的线下测试排期与官方递交动作由企业或认证代理按清单执行。",
        },
        {"t": "h3", "text": "话术四：客户担心“海外法规更新后，重新生成简报或评估报告会不会前后说法不一致、越改越偏？”"},
        {
            "t": "p",
            "text": "**标准回应：** 我们专门建立了“条文级定向增量修订 + 人工审核版本锁定”机制。法规修订时，系统绝不会把整篇简报或整套报告推倒重来，而是通过知识图谱精准定位引用了该变动条款的具体小节，仅针对变动部分生成局部修订建议；法务专家确认无误后即可锁定版本，且任何历史版本均支持双栏逐段差异比对与一键回退，彻底杜绝内容漂移。",
        },
        {"t": "h3", "text": "话术五：客户询问“公司很多业务部门都要看报告，怎么防止普通人员误改正式评估结论或随意把敏感报告导出去？”"},
        {
            "t": "p",
            "text": "**标准回应：** 平台在企业账号体系内严格区分「企业用户（编辑者）」与「普通查看者（只读用户）」。法务合规负责人作为编辑者掌握项目新建、报告修订、企业模型接口配置与制度库维护权限；业务与研发协作成员可开通只读查看者账号，仅限在线查阅共享项目或发起仅本人可见的法规问答，无法修改任何正式项目数据，且文件下载导出权限由管理员按人单独授权开关。",
        },
        {"t": "h3", "text": "话术六：客户询问“我们公司已经有十几份现成的数据安全管理制度和车载隐私政策，每次问问题都要重新上传吗？”"},
        {
            "t": "p",
            "text": "**标准回应：** 不需要重复上传。私有化版本默认为您开启「企业合规制度资料库」，法务团队把公司现行的车联网安全管理制度、隐私声明、供应商协议模板一次归档入库后，任何授权经办人在咨询助手里点击「制度库选用」即可一键调取，随时对照任意目标国最新现行法规逐条检查缺口。",
        },
    ]
    return _assemble_doc(
        context="车研数合平台 · 私有化部署方案硬件预算参考与商务应对话术手册",
        cover_parts=cover,
        first_h2="一、双模式部署总体定位与模型接口自主管控机制",
        body_blocks=blocks,
        foreign=False,
    )


def verify_docx_strict(data: bytes, label: str, *, expect_zero_han: bool = False) -> None:
    w_ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
        for xml_name in zf.namelist():
            if not xml_name.startswith("word/") or not xml_name.endswith(".xml"):
                continue
            root = ET.fromstring(zf.read(xml_name))
            text_all = "".join(root.itertext())
            if PUA_RE.search(text_all):
                raise AssertionError(f"PUA character found in {label}:{xml_name}")
            if expect_zero_han:
                m_han = HAN_RE.search(text_all)
                if m_han:
                    raise AssertionError(f"Chinese leak '{m_han.group(0)}' in foreign doc {label}:{xml_name}")
                m_deng = DENGLISCH_RE.search(text_all)
                if m_deng:
                    raise AssertionError(f"Denglisch hybrid '{m_deng.group(0)}' in German doc {label}:{xml_name}")
            else:
                m_j = JARGON_RE.search(text_all)
                if m_j:
                    raise AssertionError(f"Engineering jargon '{m_j.group(0)}' in {label}:{xml_name}")
            for el in root.iter():
                if el.tag in (f"{w_ns}sz", f"{w_ns}szCs"):
                    val = el.attrib.get(f"{w_ns}val")
                    if val and val.isdigit() and int(val) < 20:
                        raise AssertionError(f"Font size {val}<20 in {label}:{xml_name}")
                elif el.tag == f"{w_ns}color":
                    val = (el.attrib.get(f"{w_ns}val") or "").upper()
                    if val not in ("", "000000", "AUTO"):
                        raise AssertionError(f"Non-black color {val} in {label}:{xml_name}")
                elif el.tag == f"{w_ns}shd":
                    fill = (el.attrib.get(f"{w_ns}fill") or "").upper()
                    if fill not in ("", "FFFFFF", "AUTO", "NONE"):
                        raise AssertionError(f"Non-white shading {fill} in {label}:{xml_name}")
            if xml_name == "word/document.xml":
                xml_raw = zf.read(xml_name).decode("utf-8")
                if "<w:keepNext/><w:keepLines/><w:pageBreakBefore/>" not in xml_raw:
                    raise AssertionError(f"Missing deterministic cover page break in {label}")
                for ti, tbl in enumerate(root.iter(f"{w_ns}tbl")):
                    grid = tbl.find(f"{w_ns}tblGrid")
                    if grid is not None:
                        for ci, col in enumerate(grid.findall(f"{w_ns}gridCol")):
                            w = int(col.attrib.get(f"{w_ns}w", "0") or "0")
                            if 0 < w < 560:
                                raise AssertionError(f"Narrow col w={w} in {label} tbl#{ti} col#{ci}")
                    rows = tbl.findall(f"{w_ns}tr")
                    if rows:
                        tr_pr = rows[0].find(f"{w_ns}trPr")
                        if tr_pr is None or tr_pr.find(f"{w_ns}tblHeader") is None:
                            raise AssertionError(f"Missing tblHeader in {label} tbl#{ti}")


def verify_and_render_pdf(
    pdf_bytes: bytes,
    label: str,
    png_dir: Path,
    *,
    expect_zero_han: bool = False,
) -> list[Path]:
    doc = pdfium.PdfDocument(pdf_bytes)
    rendered: list[Path] = []
    try:
        n = len(doc)
        if n < 2:
            raise AssertionError(f"Expected >=2 pages (cover + body) in {label}, got {n}")
        for pi in range(n):
            tp = doc[pi].get_textpage()
            txt = tp.get_text_range() or ""
            tp.close()
            if PUA_RE.search(txt):
                raise AssertionError(f"PUA char in PDF {label} p{pi + 1}")
            if expect_zero_han:
                m_han = HAN_RE.search(txt)
                if m_han:
                    raise AssertionError(f"Chinese leak '{m_han.group(0)}' in PDF {label} p{pi + 1}")
        pages_to_render = list(range(n)) if expect_zero_han else sorted({0, 1, n - 1})
        for pi in pages_to_render:
            bmp = doc[pi].render(scale=1.6)
            pil_img = bmp.to_pil()
            out_png = png_dir / f"{label}_p{pi + 1}_of_{n}.png"
            pil_img.save(out_png)
            rendered.append(out_png)
        return rendered
    finally:
        doc.close()


def main() -> None:
    DIR_03.mkdir(parents=True, exist_ok=True)
    DIR_04_DE.mkdir(parents=True, exist_ok=True)
    # Remove any legacy 2-file German stems so DIR_04_DE contains the exact 8-category full set (16 files)
    for old_file in DIR_04_DE.iterdir():
        if old_file.is_file():
            old_file.unlink()

    png_dir = Path(
        r"C:\Users\zshan\.gemini\antigravity\brain\5f5c95f2-607f-44ff-869e-83d9abd36e24\scratch\deliverables_1204_de8_png"
    )
    png_dir.mkdir(parents=True, exist_ok=True)

    specs = [
        (
            "B1_01_DE_MELDEBOGEN",
            DIR_04_DE / "01_德语版_跨境数据传输合规申报概览表_Meldebogen",
            build_b1_01_meldebogen(),
            True,
        ),
        (
            "B1_02_DE_RISIKOBEWERTUNG",
            DIR_04_DE / "02_德语版_汽车数据跨境风险自评估报告_Risikobewertung",
            build_b1_02_risikobewertung(),
            True,
        ),
        (
            "B1_03_DE_EU_SCC_AVV",
            DIR_04_DE / "03_德语版_个人信息与车载数据跨境标准合同_EU_SCC_AVV",
            build_b1_03_eu_scc_avv(),
            True,
        ),
        (
            "B1_04_DE_ABHILFE",
            DIR_04_DE / "04_德语版_合规问题整改跟踪报告_Abhilfeverfolgung",
            build_b1_04_abhilfeverfolgung(),
            True,
        ),
        (
            "B1_05_DE_MARKTZUGANG",
            DIR_04_DE / "05_德语版_德国属地市场合规材料清单及申报说明_Marktzugang",
            build_b1_05_marktzugang(),
            True,
        ),
        (
            "B1_06_DE_DSFA",
            DIR_04_DE / "06_德语版_数据保护影响评估报告_DSFA",
            build_b1_06_dsfa(),
            True,
        ),
        (
            "B1_07_DE_LIA",
            DIR_04_DE / "07_德语版_合法利益三步测试评估报告_LIA",
            build_b1_07_lia(),
            True,
        ),
        (
            "B1_08_DE_TIA",
            DIR_04_DE / "08_德语版_数据跨境传输影响评估报告_TIA",
            build_b1_08_tia(),
            True,
        ),
        (
            "B2_ARCH_VER",
            DIR_03 / "车研数合平台_系统整体技术架构与版本管理实现机制报告",
            build_b2_architecture_and_versioning(),
            False,
        ),
        (
            "B3_ACCEPT_MAP",
            DIR_03 / "车研数合平台_对照任务书交付清单的预交付物映射与核验说明",
            build_b3_deliverables_mapping(),
            False,
        ),
        (
            "B4_HW_PLAYBOOK",
            DIR_03 / "车研数合平台_私有化部署方案硬件预算参考与商务应对话术手册",
            build_b4_hardware_budget_and_playbook(),
            False,
        ),
    ]

    for key, _, docx_bytes, zero_han in specs:
        verify_docx_strict(docx_bytes, key, expect_zero_han=zero_han)
        print(f"[OK] DOCX strict check passed: {key} ({len(docx_bytes):,} B)")

    pdfs = docx_to_pdf_many([item[2] for item in specs])
    for (key, base_path, docx_bytes, zero_han), pdf_bytes in zip(specs, pdfs, strict=True):
        docx_path = base_path.with_suffix(".docx")
        pdf_path = base_path.with_suffix(".pdf")
        docx_path.write_bytes(docx_bytes)
        pdf_path.write_bytes(pdf_bytes)
        pngs = verify_and_render_pdf(pdf_bytes, key, png_dir, expect_zero_han=zero_han)
        print(f"[OK] Wrote {docx_path.name} + {pdf_path.name} ({len(pdf_bytes):,} B) -> {[p.name for p in pngs]}")

    de_zip = DIR_04_DE.with_suffix(".zip")
    with zipfile.ZipFile(de_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf_de:
        for f_de in sorted(DIR_04_DE.iterdir()):
            if f_de.is_file():
                zf_de.write(f_de, arcname=f"{DIR_04_DE.name}/{f_de.name}")
    print(f"[OK] Synced {de_zip.name} ({de_zip.stat().st_size:,} B)")


if __name__ == "__main__":
    main()
