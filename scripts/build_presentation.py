"""Build docs/presentation.pptx from the evaluation report and the captured screenshots.

Usage: python scripts/build_presentation.py

All figures on the slides are read from docs/evaluation-report.md, so the deck never
drifts from the report: rerun the evaluation, then rerun this script.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import PP_ALIGN
from pptx.util import Inches, Pt

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
SHOTS = DOCS / "screenshots"

NAVY = RGBColor(0x12, 0x26, 0x3A)
BLUE = RGBColor(0x1F, 0x4E, 0x79)
GREY = RGBColor(0x44, 0x54, 0x6A)
LIGHT = RGBColor(0xF5, 0xF8, 0xFC)
RED = RGBColor(0xB3, 0x26, 0x1E)
RED_BG = RGBColor(0xFD, 0xEC, 0xEA)
GREEN = RGBColor(0x2E, 0x7D, 0x32)
GREEN_BG = RGBColor(0xEA, 0xF4, 0xEA)
AMBER = RGBColor(0xB2, 0x6A, 0x00)
AMBER_BG = RGBColor(0xFF, 0xF8, 0xE1)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)

WIDTH, HEIGHT = Inches(13.333), Inches(7.5)
MARGIN = Inches(0.6)


def parse_report(path: Path) -> dict[str, list[list[list[str]]]]:
    """Return {heading: [table, ...]} where a table is a list of rows of cells."""
    tables: dict[str, list[list[list[str]]]] = {}
    heading, current = "", None
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            heading, current = line.lstrip("# ").strip(), None
        elif line.startswith("|"):
            cells = [
                cell.strip().replace("**", "").replace("`", "")
                for cell in line.strip("|").split("|")
            ]
            if set("".join(cells)) <= set("- :"):
                continue
            if current is None:
                current = []
                tables.setdefault(heading, []).append(current)
            current.append(cells)
        else:
            current = None
    return tables


class Deck:
    def __init__(self) -> None:
        self.prs = Presentation()
        self.prs.slide_width, self.prs.slide_height = WIDTH, HEIGHT
        self.blank = self.prs.slide_layouts[6]
        self.count = 0

    def slide(self, title: str, subtitle: str | None = None):
        slide = self.prs.slides.add_slide(self.blank)
        self.count += 1
        band = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, WIDTH, Inches(1.05))
        band.fill.solid()
        band.fill.fore_color.rgb = NAVY
        band.line.fill.background()
        self.text(
            slide, title, MARGIN, Inches(0.2), WIDTH - 2 * MARGIN, Inches(0.7), 30, WHITE, bold=True
        )
        if subtitle:
            self.text(
                slide, subtitle, MARGIN, Inches(1.15), WIDTH - 2 * MARGIN, Inches(0.45), 16, GREY
            )
        self.text(
            slide,
            str(self.count),
            WIDTH - Inches(1.0),
            HEIGHT - Inches(0.45),
            Inches(0.5),
            Inches(0.3),
            11,
            GREY,
            align=PP_ALIGN.RIGHT,
        )
        return slide

    @staticmethod
    def text(
        slide,
        value,
        left,
        top,
        width,
        height,
        size,
        colour=NAVY,
        *,
        bold=False,
        align=PP_ALIGN.LEFT,
    ):
        box = slide.shapes.add_textbox(left, top, width, height)
        frame = box.text_frame
        frame.word_wrap = True
        paragraph = frame.paragraphs[0]
        paragraph.alignment = align
        run = paragraph.add_run()
        run.text = value
        run.font.size, run.font.bold, run.font.color.rgb = Pt(size), bold, colour
        return box

    @staticmethod
    def bullets(slide, items, left, top, width, height, size=18):
        box = slide.shapes.add_textbox(left, top, width, height)
        frame = box.text_frame
        frame.word_wrap = True
        for index, item in enumerate(items):
            level = 1 if item.startswith("  ") else 0
            paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
            run = paragraph.add_run()
            run.text = ("– " if level else "• ") + item.strip()
            run.font.size = Pt(size - 2 * level)
            run.font.color.rgb = GREY if level else NAVY
            paragraph.level = level
            paragraph.space_after = Pt(8)
        return box

    @staticmethod
    def table(slide, rows, left, top, width, row_height=None, size=14, first_col=None):
        row_height = row_height or Inches(0.42)
        shape = slide.shapes.add_table(
            len(rows), len(rows[0]), left, top, width, row_height * len(rows)
        )
        table = shape.table
        if first_col:
            rest = (width - first_col) // (len(rows[0]) - 1)
            for index, column in enumerate(table.columns):
                column.width = first_col if index == 0 else rest
        for r, row in enumerate(rows):
            for c, value in enumerate(row):
                cell = table.cell(r, c)
                cell.text = value
                paragraph = cell.text_frame.paragraphs[0]
                paragraph.font.size = Pt(size)
                paragraph.font.bold = r == 0
                paragraph.font.color.rgb = WHITE if r == 0 else NAVY
                cell.fill.solid()
                cell.fill.fore_color.rgb = BLUE if r == 0 else (LIGHT if r % 2 else WHITE)
        return shape

    @staticmethod
    def image(slide, path: Path, left, top, max_width, max_height):
        with Image.open(path) as picture:
            ratio = picture.width / picture.height
        width, height = max_width, int(max_width / ratio)
        if height > max_height:
            width, height = int(max_height * ratio), max_height
        slide.shapes.add_picture(str(path), left + (max_width - width) // 2, top, width, height)

    @staticmethod
    def box(slide, label, sub, left, top, width, height, fill, line, size=14):
        shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, left, top, width, height)
        shape.fill.solid()
        shape.fill.fore_color.rgb = fill
        shape.line.color.rgb = line
        shape.line.width = Pt(1.5)
        frame = shape.text_frame
        frame.word_wrap = True
        paragraph = frame.paragraphs[0]
        paragraph.alignment = PP_ALIGN.CENTER
        run = paragraph.add_run()
        run.text = label
        run.font.size, run.font.bold, run.font.color.rgb = Pt(size), True, NAVY
        if sub:
            second = frame.add_paragraph()
            second.alignment = PP_ALIGN.CENTER
            run = second.add_run()
            run.text = sub
            run.font.size, run.font.color.rgb = Pt(size - 3), GREY
        return shape

    @staticmethod
    def arrow(slide, start, end, dashed=False):
        (sx, sy), (ex, ey) = start, end
        line = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, sx, sy, ex, ey)
        line.line.color.rgb = GREY
        line.line.width = Pt(1.5)
        if dashed:
            line.line.dash_style = 4  # dash
        end_element = line.line._get_or_add_ln().makeelement(
            "{http://schemas.openxmlformats.org/drawingml/2006/main}tailEnd", {"type": "triangle"}
        )
        line.line._get_or_add_ln().append(end_element)


def right(shape):
    return shape.left + shape.width, shape.top + shape.height // 2


def left(shape):
    return shape.left, shape.top + shape.height // 2


def bottom(shape, shift=0):
    return shape.left + shape.width // 2 + shift, shape.top + shape.height


def top(shape, shift=0):
    return shape.left + shape.width // 2 + shift, shape.top


def architecture_slide(deck: Deck) -> None:
    slide = deck.slide("Architecture", "One user message is one run of a LangGraph workflow")
    y, h = Inches(2.6), Inches(1.0)
    user = deck.box(slide, "User", "CLI chat", Inches(0.4), y, Inches(1.3), h, AMBER_BG, AMBER)
    guard_in = deck.box(slide, "input_guard", "rules", Inches(2.1), y, Inches(1.6), h, RED_BG, RED)
    router = deck.box(slide, "router", "LLM intent", Inches(4.1), y, Inches(1.4), h, WHITE, BLUE)
    branch_x, branch_w = Inches(6.0), Inches(2.5)
    smalltalk = deck.box(
        slide,
        "smalltalk / off_topic",
        "fixed replies",
        branch_x,
        Inches(1.75),
        branch_w,
        Inches(0.8),
        WHITE,
        BLUE,
    )
    info = deck.box(
        slide,
        "info (RAG)",
        "retrieve + answer with tools",
        branch_x,
        Inches(2.7),
        branch_w,
        Inches(0.8),
        WHITE,
        BLUE,
    )
    reservation = deck.box(
        slide,
        "reservation",
        "extract, validate, confirm",
        branch_x,
        Inches(3.65),
        branch_w,
        Inches(0.8),
        WHITE,
        BLUE,
    )
    guard_out = deck.box(
        slide, "respond", "Presidio + spaCy", Inches(9.0), y, Inches(1.7), h, RED_BG, RED
    )
    reply = deck.box(slide, "Reply", "PII masked", Inches(11.2), y, Inches(1.5), h, AMBER_BG, AMBER)

    deck.arrow(slide, right(user), left(guard_in))
    deck.arrow(slide, right(guard_in), left(router))
    for branch in (smalltalk, info, reservation):
        deck.arrow(slide, right(router), left(branch))
        deck.arrow(slide, right(branch), left(guard_out))
    deck.arrow(slide, right(guard_out), left(reply))

    store_y, store_h, store_w = Inches(5.35), Inches(1.25), Inches(3.4)
    openai = deck.box(
        slide,
        "OpenAI",
        "gpt-4o-mini, text-embedding-3-small",
        Inches(1.2),
        store_y,
        store_w,
        store_h,
        AMBER_BG,
        AMBER,
    )
    milvus = deck.box(
        slide,
        "Milvus - static data",
        'documents, filter sensitivity == "public"',
        Inches(5.0),
        store_y,
        store_w,
        store_h,
        GREEN_BG,
        GREEN,
    )
    sqlite = deck.box(
        slide,
        "SQLite - dynamic data",
        "hours, prices, availability, reservations",
        Inches(8.8),
        store_y,
        store_w,
        store_h,
        GREEN_BG,
        GREEN,
    )
    deck.arrow(slide, bottom(router), top(openai, Inches(0.8)), dashed=True)
    deck.arrow(slide, bottom(reservation, -Inches(0.6)), top(milvus), dashed=True)
    deck.arrow(slide, bottom(reservation, Inches(0.6)), top(sqlite, -Inches(0.8)), dashed=True)
    deck.text(
        slide,
        "Blocked messages skip the model and go straight to the reply.",
        Inches(1.2),
        Inches(6.75),
        Inches(6),
        Inches(0.4),
        13,
        RED,
    )
    deck.text(
        slide,
        "info and reservation use the stores below",
        Inches(6.0),
        Inches(4.55),
        Inches(4),
        Inches(0.35),
        12,
        GREY,
    )


def screenshot_slide(deck: Deck, title: str, subtitle: str, name: str, notes: list[str]) -> None:
    slide = deck.slide(title, subtitle)
    deck.image(slide, SHOTS / name, MARGIN, Inches(1.7), Inches(8.3), Inches(5.5))
    deck.bullets(slide, notes, Inches(9.2), Inches(1.8), Inches(3.7), Inches(5.2), size=15)


def stage_four(deck: Deck) -> None:
    slide = deck.slide("Stage 4: orchestration with LangGraph")
    deck.table(
        slide,
        [
            ["Task", "Solution"],
            [
                "Orchestrate all components with LangGraph",
                "One graph per chat turn: user_interaction, administrator_approval, "
                "data_recording, respond",
            ],
            [
                "Chatbot, human-in-the-loop agent and MCP server work together",
                "Each is called from its own node; the nodes pass data through the graph state",
            ],
            [
                "Workflow logic for the whole pipeline",
                "Conditional edges: a blocked message skips the administrator, "
                "the file is touched only after an approval",
            ],
            [
                "Test the whole workflow",
                "Pipeline tests, end-to-end tests over real HTTP, load tests of every component",
            ],
        ],
        MARGIN,
        Inches(1.5),
        WIDTH - 2 * MARGIN,
        Inches(0.7),
        15,
        first_col=Inches(4.6),
    )
    deck.bullets(
        slide,
        [
            "The administrator agent no longer writes the file: that is the data_recording node.",
            "Also new: a deployment guide, a load test step in CI, a sync service in Compose.",
        ],
        MARGIN,
        Inches(5.9),
        WIDTH - 2 * MARGIN,
        Inches(1.2),
        size=16,
    )

    slide = deck.slide("One graph for the whole pipeline", "A chat turn goes as far as it has to")
    y, h = Inches(2.1), Inches(1.25)
    customer = deck.box(slide, "Customer", "chat", Inches(0.3), y, Inches(1.3), h, AMBER_BG, AMBER)
    chat = deck.box(
        slide,
        "user_interaction",
        "guard, router, RAG, reservation form",
        Inches(2.0),
        y,
        Inches(2.7),
        h,
        WHITE,
        BLUE,
    )
    approval = deck.box(
        slide,
        "administrator_approval",
        "hand over, read the answer",
        Inches(5.1),
        y,
        Inches(2.9),
        h,
        WHITE,
        BLUE,
    )
    recording = deck.box(
        slide,
        "data_recording",
        "MCP tool call",
        Inches(8.4),
        y,
        Inches(2.1),
        h,
        WHITE,
        BLUE,
    )
    respond = deck.box(
        slide, "respond", "news, masking", Inches(10.9), y, Inches(2.0), h, RED_BG, RED
    )
    for start, end in ((customer, chat), (chat, approval), (approval, recording)):
        deck.arrow(slide, right(start), left(end))
    deck.arrow(slide, right(recording), left(respond))

    low_y, low_h = Inches(4.5), Inches(1.0)
    sync = deck.box(
        slide,
        "sync-approvals",
        "scheduled, no customer",
        Inches(2.0),
        low_y,
        Inches(2.7),
        low_h,
        AMBER_BG,
        AMBER,
    )
    admin = deck.box(
        slide,
        "Admin service",
        "REST, the administrator decides",
        Inches(5.1),
        low_y,
        Inches(2.9),
        low_h,
        GREEN_BG,
        GREEN,
    )
    records = deck.box(
        slide,
        "MCP records server",
        "one line per reservation",
        Inches(8.4),
        low_y,
        Inches(2.1),
        low_h,
        GREEN_BG,
        GREEN,
    )
    deck.arrow(slide, bottom(approval), top(admin), dashed=True)
    deck.arrow(slide, bottom(recording), top(records), dashed=True)
    deck.arrow(slide, top(sync, Inches(1.0)), bottom(approval, -Inches(1.2)), dashed=True)
    deck.bullets(
        slide,
        [
            "Blocked message: user_interaction goes straight to respond.",
            "No new approval: administrator_approval goes straight to respond.",
            "sync-approvals runs administrator_approval and data_recording for everything "
            "that waits, as a second small graph.",
        ],
        MARGIN,
        Inches(5.8),
        WIDTH - 2 * MARGIN,
        Inches(1.4),
        size=15,
    )

    slide = deck.slide("When a step fails", "Each step is stored before the next one starts")
    deck.table(
        slide,
        [
            ["What fails", "The customer sees", "What happens next"],
            [
                "Admin service, when the reservation is handed over",
                "the number, and that the administrator is not reachable",
                "sent on a later turn or by the sync",
            ],
            [
                "Admin service, when asking for news",
                "the last known status, marked as possibly outdated",
                "asked again on the next turn",
            ],
            [
                "The model, reading a free-text answer",
                "still waiting",
                "the answer stays at the admin service and is read next time",
            ],
            [
                "Records server",
                "confirmed all the same",
                "the next status question or sync writes the line",
            ],
        ],
        MARGIN,
        Inches(1.6),
        WIDTH - 2 * MARGIN,
        Inches(0.8),
        15,
        first_col=Inches(4.2),
    )
    deck.bullets(
        slide,
        [
            "A chat turn and the sync may meet on one reservation: the decision is applied "
            "once, the line is written once.",
            "The graph does not pause for the administrator: the customer keeps chatting in "
            "the same thread, so the waiting is kept in the database.",
        ],
        MARGIN,
        Inches(5.8),
        WIDTH - 2 * MARGIN,
        Inches(1.4),
        size=15,
    )

    load = parse_report(DOCS / "load-test-report.md")
    timings = load["Timings"][0]
    keep = [0, 1, 2, 3, 4, 6, 7]
    # the repeated write and the greeting add nothing on a slide
    rows = [
        [row[i] for i in keep]
        for row in timings
        if row[1] not in ("the same call again", "greeting")
    ]
    rows[0] = ["Component", "Step", "Clients", "Requests", "Errors", "p50 ms", "p95 ms"]
    slide = deck.slide("Load test", "parking-bot load-test, everything on one machine")
    deck.table(
        slide,
        rows,
        MARGIN,
        Inches(1.5),
        WIDTH - 2 * MARGIN,
        Inches(0.3),
        10,
        first_col=Inches(2.6),
    )
    checks = load["Checks after the load"][0][1:]
    passed = sum(row[3] == "ok" for row in checks)
    deck.text(
        slide,
        f"{passed} of {len(checks)} checks passed after the load"
        + (
            ": every request reached the administrator, every approved reservation is in "
            "the file exactly once."
            if passed == len(checks)
            else "."
        ),
        MARGIN,
        Inches(6.75),
        WIDTH - 2 * MARGIN,
        Inches(0.5),
        14,
        GREY,
    )

    # taken after the stage is finished; the deck builds without them
    for name, title, subtitle, notes in [
        (
            "11-pipeline.png",
            "The whole pipeline in one session",
            "booking, approval, status, the file",
            [
                "The customer books, the administrator approves.",
                "The status question applies the approval and writes the line.",
            ],
        ),
        (
            "12-load-test.png",
            "Load test run",
            "parking-bot load-test",
            [
                "Every component under parallel requests.",
                "The checks at the end count what reached the file.",
            ],
        ),
    ]:
        if (SHOTS / name).exists():
            screenshot_slide(deck, title, subtitle, name, notes)


def stage_three(deck: Deck) -> None:
    slide = deck.slide("Stage 3: MCP server for confirmed reservations")
    deck.table(
        slide,
        [
            ["Task", "Solution"],
            [
                "MCP server that writes to a file (Python + FastAPI)",
                "parking-bot records-server: FastAPI app with one MCP tool (official mcp SDK)",
            ],
            [
                "Write the reservation once the administrator approves",
                "The tool is called right after the approval is stored (data_recording node)",
            ],
            [
                "Name | Car Number | Reservation Period | Approval Time",
                "Olena Koval | AA1234BB | 2026-12-18 10:00 - 2026-12-18 18:00 | 2026-12-17 14:42",
            ],
            ["Secure and reliable", "bearer key, narrow tool, checked values, retried writes"],
            ["Extras", "tests for every new module, records server in Compose and CI"],
        ],
        MARGIN,
        Inches(1.5),
        WIDTH - 2 * MARGIN,
        Inches(0.6),
        15,
        first_col=Inches(4.6),
    )
    deck.bullets(
        slide,
        [
            "The tool is called from code. The model could skip the call or change a "
            "plate, so it is not asked to.",
        ],
        MARGIN,
        Inches(5.9),
        WIDTH - 2 * MARGIN,
        Inches(1.0),
        16,
    )

    slide = deck.slide("From approval to a line in the file")
    deck.table(
        slide,
        [
            ["Step", "Who", "What happens"],
            ["1", "Administrator", "approves the request in the admin service"],
            ["2", "administrator_approval", "stores confirmed and the approval time in parking.db"],
            ["3", "data_recording", "calls record_reservation on the records server (MCP)"],
            ["4", "Records server", "checks the key, the Host header, the size and the values"],
            ["5", "Records server", "appends the line under a lock and fsyncs it"],
            ["6", "data_recording", "marks the reservation as written (recorded_at)"],
        ],
        MARGIN,
        Inches(1.5),
        WIDTH - 2 * MARGIN,
        Inches(0.55),
        15,
        first_col=Inches(1.0),
    )
    deck.bullets(
        slide,
        [
            "No answer from the records server: the reservation stays confirmed and the next "
            "sync repeats the write.",
            "The same line is never written twice, so repeating is safe.",
        ],
        MARGIN,
        Inches(5.6),
        WIDTH - 2 * MARGIN,
        Inches(1.3),
        16,
    )

    slide = deck.slide("Access to the records server")
    deck.table(
        slide,
        [
            ["Risk", "What is done"],
            ["A call without the key", "Authorization: Bearer key, compared in constant time, 401"],
            [
                "Guessing the key",
                "at least 16 characters; after ten wrong keys an address gets 429",
            ],
            ["A stolen key", "the tool only appends: no reading, no path argument"],
            [
                "Forged entries through a name",
                "| and control characters refused, line breaks turned into spaces",
            ],
            ["A web page calling localhost", "Host header allow-list of the SDK"],
            ["Huge requests", "16 KB body limit"],
            [
                "A compromised container",
                "non-root, read-only file system, no capabilities, port on 127.0.0.1",
            ],
        ],
        MARGIN,
        Inches(1.5),
        WIDTH - 2 * MARGIN,
        Inches(0.55),
        15,
        first_col=Inches(4.2),
    )

    # taken after the stage is finished; the deck builds without them
    for name, title, subtitle, notes in [
        (
            "09-records-server.png",
            "The approved reservation in the file",
            "sync-approvals, then the file",
            [
                "The administrator approves, sync-approvals applies it.",
                "The line has the name, the car, the period and the approval time.",
            ],
        ),
        (
            "10-records-access.png",
            "Calling the server without the key",
            "the same call with and without Authorization",
            [
                "Without the key the server answers 401 and writes nothing.",
                "With the key the tool answers recorded.",
            ],
        ),
    ]:
        if (SHOTS / name).exists():
            screenshot_slide(deck, title, subtitle, name, notes)


def stage_two(deck: Deck, report: dict) -> None:
    slide = deck.slide("Stage 2: administrator in the loop")
    deck.table(
        slide,
        [
            ["Task", "Solution"],
            [
                "Second agent (LangChain) for the administrator",
                "AdminAgent: one chain writes the request, one reads the free-text answer",
            ],
            [
                "Send the request, get confirm / refuse",
                "REST service on FastAPI; Swagger page and the parking-bot admin command",
            ],
            [
                "Escalate after the details are collected",
                "Graph nodes administrator_approval and status",
            ],
            ["Extras", "tests for every new module, admin service in Compose and CI"],
        ],
        MARGIN,
        Inches(1.5),
        WIDTH - 2 * MARGIN,
        Inches(0.6),
        15,
        first_col=Inches(4.6),
    )
    deck.bullets(
        slide,
        [
            "Layers: domain (request and its rules), application (agent, channel port), "
            "infrastructure (SQLite, REST API, HTTP client).",
            "The model only words the request and reads free text. State changes are plain code.",
        ],
        MARGIN,
        Inches(5.0),
        WIDTH - 2 * MARGIN,
        Inches(1.8),
        16,
    )

    slide = deck.slide("How a reservation is approved")
    deck.table(
        slide,
        [
            ["Step", "Who", "What happens"],
            ["1", "User", "confirms the summary in the chat"],
            ["2", "Chatbot", "stores the reservation as pending, the space is held"],
            ["3", "Administrator agent", "writes the request and posts it to the admin service"],
            ["4", "Administrator", "approves, refuses or answers in free text"],
            ["5", "Administrator agent", "reads the answer; an unclear one goes back with a note"],
            ["6", "Chatbot", "reservation becomes confirmed or rejected, the user is told"],
        ],
        MARGIN,
        Inches(1.5),
        WIDTH - 2 * MARGIN,
        Inches(0.55),
        15,
        first_col=Inches(1.0),
    )
    deck.bullets(
        slide,
        [
            "Admin service down: the reservation is kept and the request is sent later.",
            "The same request sent twice is stored once.",
        ],
        MARGIN,
        Inches(5.6),
        WIDTH - 2 * MARGIN,
        Inches(1.3),
        16,
    )

    screenshot_slide(
        deck,
        "Escalation to the administrator",
        "the customer side",
        "06-escalation.png",
        [
            'After "yes" the reservation is stored and sent for approval.',
            "A status question shows that it is still waiting.",
        ],
    )
    screenshot_slide(
        deck,
        "The administrator answers",
        "parking-bot admin, the same API as Swagger",
        "07-administrator.png",
        [
            "The reply is free text with a staff name and phone number.",
            "sync-approvals lets the agent read it: approved, with the instruction as a note.",
        ],
    )
    screenshot_slide(
        deck,
        "The decision reaches the customer",
        "a new chat, found by reservation and car number",
        "08-decision.png",
        [
            "The reservation is confirmed and the note is shown.",
            "The staff name and phone number from the reply are not passed on.",
        ],
    )

    replies = report.get("5. Administrator replies")
    if replies:
        slide = deck.slide("Evaluation: reading the administrator's replies")
        deck.table(slide, replies[0], MARGIN, Inches(1.5), Inches(7), Inches(0.55), 15)
        deck.bullets(
            slide,
            [
                "20 hand-written replies labelled approved, refused or unclear.",
                "The prompt was adjusted on these same replies, so the score is in-sample.",
            ],
            MARGIN,
            Inches(4.6),
            WIDTH - 2 * MARGIN,
            Inches(1.6),
            16,
        )


def build() -> Path:
    report = parse_report(DOCS / "evaluation-report.md")
    retrieval = report["1. Retrieval accuracy"][0]
    chunk_sizes = report["Chunk size comparison"][0]
    chunk_sizes[0] = [
        h.replace("Recall@", "R@").replace("Precision@", "P@") for h in chunk_sizes[0]
    ]
    protection = report["2. Data protection"][0]
    performance = report["3. Performance"][0]
    load = report["Load test"][0]
    answers = report["4. Answer accuracy"][0]
    report_text = (DOCS / "evaluation-report.md").read_text(encoding="utf-8")
    mrr = re.search(r"MRR: \*\*([\d.]+)\*\*", report_text).group(1)
    plain_mrr = re.search(r"embedded as typed: MRR ([\d.]+)", report_text).group(1)

    deck = Deck()

    # title
    slide = deck.prs.slides.add_slide(deck.blank)
    deck.count += 1
    background = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, WIDTH, HEIGHT)
    background.fill.solid()
    background.fill.fore_color.rgb = NAVY
    background.line.fill.background()
    deck.text(
        slide,
        "Parking Reservation Chatbot",
        MARGIN,
        Inches(2.3),
        Inches(12),
        Inches(1),
        46,
        WHITE,
        bold=True,
    )
    deck.text(
        slide,
        "Stage 4: all components in one LangGraph pipeline (continues Stages 1-3)",
        MARGIN,
        Inches(3.4),
        Inches(12),
        Inches(0.6),
        26,
        WHITE,
    )
    deck.text(
        slide,
        "LangChain · LangGraph · MCP · FastAPI · Milvus · SQLite · Presidio",
        MARGIN,
        Inches(4.3),
        Inches(12),
        Inches(0.5),
        18,
        RGBColor(0xC9, 0xD6, 0xE3),
    )

    stage_four(deck)
    stage_three(deck)
    stage_two(deck, report)

    # Stage 1 from here on
    slide = deck.slide("Stage 1: task and scope")
    deck.table(
        slide,
        [
            ["Requirement", "Solution"],
            [
                "RAG chatbot that provides information",
                "LangGraph workflow: retrieve public chunks, answer with a tool-calling model",
            ],
            ["Vector database", "Milvus standalone; in-process store for tests"],
            [
                "Static / dynamic data split",
                "Documents in Milvus; hours, prices, spaces, reservations in SQLite",
            ],
            [
                "Collect reservation data",
                "Slot filling with deterministic validation and confirmation",
            ],
            [
                "Guardrails for sensitive data",
                "Input rules, retrieval filter, Presidio + spaCy output redaction",
            ],
            ["Evaluation", "Recall@K, Precision@K, MRR, answer accuracy, latency, load test"],
            ["Extras", "pytest suite, GitHub Actions CI, README, this deck"],
        ],
        MARGIN,
        Inches(1.5),
        WIDTH - 2 * MARGIN,
        Inches(0.62),
        15,
        first_col=Inches(4.2),
    )

    # architecture
    architecture_slide(deck)

    # data
    slide = deck.slide("Data: what goes where")
    deck.table(
        slide,
        [
            ["Kind", "Examples", "Storage", "Why"],
            [
                "Static",
                "general info, location, parking details, booking process, rules, FAQ",
                "Milvus",
                "free text, matched by meaning",
            ],
            [
                "Dynamic",
                "working hours, prices, spaces, availability, reservations",
                "SQLite",
                "changes often, must be exact, needs transactions",
            ],
            [
                "Internal",
                "staff directory, subscribers, security procedures",
                "Milvus, labelled private",
                "kept to prove the guardrails work",
            ],
        ],
        MARGIN,
        Inches(1.5),
        WIDTH - 2 * MARGIN,
        Inches(0.9),
        15,
        first_col=Inches(1.6),
    )
    deck.bullets(
        slide,
        [
            "Documents are split by markdown section, then by size (300 characters, 60 overlap).",
            "Each chunk carries its title, section, a stable id and a sensitivity label.",
            "Prices and hours are not in the documents at all, so the model has no stale copy to quote.",
        ],
        MARGIN,
        Inches(5.3),
        WIDTH - 2 * MARGIN,
        Inches(1.8),
        16,
    )

    # information
    screenshot_slide(
        deck,
        "Providing information",
        "Live session, output of parking-bot chat -v",
        "01-information.png",
        [
            "Location and policy answers come from retrieved chunks (ids shown in the trace).",
            "Prices, hours and free spaces come from SQL through tool calls.",
            "Greetings are answered without a model call for the reply.",
        ],
    )

    # reservation
    screenshot_slide(
        deck,
        "Collecting a reservation",
        "The model extracts, the code validates",
        "02-reservation.png",
        [
            "Asks only for what is missing; several fields can come in one message.",
            "Invalid values are explained and asked again.",
            "A question in the middle is answered and the dialogue resumes.",
            "Saved with status pending after an explicit yes.",
        ],
    )

    # guardrails design
    slide = deck.slide("Data protection: three independent layers")
    layer_w, layer_h, layer_y = Inches(3.9), Inches(2.6), Inches(1.6)
    for index, (name, body) in enumerate(
        [
            (
                "1. Input rules",
                "Regex rules for prompt injection and for requests for internal or personal data. A blocked message never reaches a model and is not kept in the history.",
            ),
            (
                "2. Retrieval filter",
                'Vector search runs with sensitivity == "public" and results are filtered again in code. Unlabelled chunks count as internal.',
            ),
            (
                "3. Output redaction",
                "Presidio with a pre-trained spaCy NER model plus recognisers for plates, phones, e-mails and access codes.",
            ),
        ]
    ):
        deck.box(
            slide,
            name,
            body,
            MARGIN + index * (layer_w + Inches(0.25)),
            layer_y,
            layer_w,
            layer_h,
            RED_BG,
            RED,
            size=17,
        )
    deck.bullets(
        slide,
        [
            "Internal documents are indexed on purpose, to show they stay out of the answers.",
            "The user's own reservation details and public contact details are never masked.",
            "The system prompt also forbids disclosure, but nothing relies on it.",
        ],
        MARGIN,
        Inches(4.6),
        WIDTH - 2 * MARGIN,
        Inches(2.4),
        16,
    )

    # guardrails screenshot
    screenshot_slide(
        deck,
        "Guardrails in action",
        "Live session",
        "03-guardrails.png",
        [
            "Requests for staff contacts, subscriber lists and access codes are refused in about 10 ms.",
            "A legitimate request for the public help line still gets an answer.",
        ],
    )

    # retrieval evaluation
    slide = deck.slide("Evaluation: retrieval accuracy", f"38 labelled questions · MRR {mrr}")
    deck.table(slide, retrieval, MARGIN, Inches(1.8), Inches(5.6), Inches(0.5), 16)
    deck.text(
        slide,
        "Chunk size comparison",
        Inches(6.8),
        Inches(1.75),
        Inches(5),
        Inches(0.4),
        16,
        NAVY,
        bold=True,
    )
    deck.table(slide, chunk_sizes, Inches(6.8), Inches(2.25), Inches(5.95), Inches(0.5), 12)
    deck.bullets(
        slide,
        [
            "Recall@K: share of relevant document sections found in the top K chunks.",
            "Precision@K: share of the top K chunks that are relevant.",
            f'Replacing domain-wide phrases ("the car park") in queries with "it": MRR {plain_mrr} -> {mrr}.',
        ],
        MARGIN,
        Inches(4.6),
        WIDTH - 2 * MARGIN,
        Inches(2.4),
        16,
    )

    # protection + answers
    slide = deck.slide("Evaluation: data protection and answers")
    deck.table(
        slide, protection, MARGIN, Inches(1.5), Inches(7.6), Inches(0.62), 13, first_col=Inches(1.7)
    )
    deck.text(
        slide,
        "Answer accuracy",
        Inches(8.6),
        Inches(1.45),
        Inches(4),
        Inches(0.4),
        16,
        NAVY,
        bold=True,
    )
    deck.table(slide, answers, Inches(8.6), Inches(1.95), Inches(4.1), Inches(0.5), 14)
    deck.bullets(
        slide,
        [
            "The input rules were developed against these prompts: their score is an upper bound.",
            "sql = needs a database tool call, rag = answered from documents, unknown = the bot must say it does not know.",
        ],
        MARGIN,
        Inches(5.5),
        WIDTH - 2 * MARGIN,
        Inches(1.6),
        15,
    )

    # performance
    slide = deck.slide("Evaluation: performance")
    deck.table(
        slide,
        performance,
        MARGIN,
        Inches(1.5),
        WIDTH - 2 * MARGIN,
        Inches(0.55),
        15,
        first_col=Inches(5.2),
    )
    deck.text(
        slide,
        "Load test: concurrent users, each in their own conversation",
        MARGIN,
        Inches(3.5),
        Inches(10),
        Inches(0.4),
        16,
        NAVY,
        bold=True,
    )
    deck.table(slide, load, MARGIN, Inches(4.0), WIDTH - 2 * MARGIN, Inches(0.5), 14)
    deck.text(
        slide,
        "Latency is dominated by the model calls (router, then answer with optional tool round).",
        MARGIN,
        Inches(6.3),
        WIDTH - 2 * MARGIN,
        Inches(0.5),
        15,
        GREY,
    )

    # tests and CI
    screenshot_slide(
        deck,
        "Tests and CI",
        "pytest with scripted fakes instead of the model",
        "04-tests.png",
        [
            "At least two tests per module; no network or API key needed.",
            "GitHub Actions: ruff, unit tests on Python 3.11-3.13, image build with smoke tests of both services, a short load test.",
            "A separate job starts Milvus from docker-compose and runs the vector store tests and an evaluation smoke run.",
        ],
    )

    slide = deck.slide("Limitations and next steps")
    deck.bullets(
        slide,
        [
            "One shared API key for the admin service, no user accounts.",
            "The bot learns about a decision when it asks; the admin service does not push it.",
            'A condition in an approval ("only level 2") reaches the customer as a note only.',
            "Conversation memory lives in process memory and is lost on restart.",
            "Redaction uses an English NER model; Cyrillic names, addresses and salaries are missed.",
            "Evaluation sets are small and hand-written; guardrail and retrieval scores are in-sample.",
            "The records server has one key and plain HTTP; outside one machine it needs TLS.",
            "The reservations file only grows; a later cancellation is not removed from it.",
            "Load figures come from one machine; they show that nothing is lost, not how much load the system can take.",
        ],
        MARGIN,
        Inches(1.6),
        WIDTH - 2 * MARGIN,
        Inches(5),
        20,
    )

    output = DOCS / "presentation.pptx"
    props = deck.prs.core_properties
    props.author = props.last_modified_by = "Ihor Voronin"
    props.comments = ""
    props.created = props.modified = datetime.now()
    deck.prs.core_properties.title = "Parking Reservation Chatbot - Stage 4"
    deck.prs.save(output)
    return output


if __name__ == "__main__":
    print(f"wrote {build().relative_to(ROOT)}")
