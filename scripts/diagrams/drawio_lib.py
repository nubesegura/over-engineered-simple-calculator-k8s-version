# Vendored copy of the house draw.io builder library (not part of the application): lint, format and types off.
# ruff: noqa
# mypy: ignore-errors
# fmt: off
"""draw.io (mxGraph) builder for the house architecture diagrams, AWS and Azure (standard library only).

Absolute coordinates, hand-routed arrows: draw containers first, then icons and boxes, then arrows, then the legend.

    d = Diagram(name, width, height, cloud="aws"|"azure", embed_icons=False, icons_dir=None)
    d.navy, d.cat                      palette of the cloud (module NAVY and CAT are the AWS values; PALETTE has both)
    d.title_bar(text, subtitle="", draft="")          navy bar; draft="spec 001" adds the DRAFT marker
    d.container(id, x, y, w, h, label, kind, title="top|bottom", **box_args)
        kind: account, region, vpc, subnet, stack (orange stroke), external (grey dashed), band, tenant,
              management_group, subscription, resource_group
    d.lane(id, y, h, label, tint)      swimlane with its label box; tint = category, colour or (fill, stroke)
    d.node(id, x, y, w, h, title, role, stroke)       text-only box of a layers diagram
    d.box(...), d.text(...)            raw box and free text (same arguments as the earlier copies of this library)
    d.icon(id, cx, cy, name, cat, label, lab="below|above|left|right")       78 px icon centred on (cx, cy)
    d.edge(src, dst, exit_xy, entry_xy, pts, num=None|int|"auto", dashed, color, lp, kind)
        kind: call (solid), event or trust (dashed), alert (red dashed), replication (dotted),
              control (orange dashed), external (grey dashed); d.numbers lists the numbers used
    d.legend(x, y, w, items, notes)    two-column numbered legend; items = [(number | (numbers) | None, text)]
    d.validate()                       findings [(level, code, message)], level ERROR, WARN or INFO
    d.xml()                            file content (raises if it does not parse)
    d.write(docs_dir, base_name, png=False, html_dir=None)    .drawio (UTF-8, LF), optional viewer page and PNG
    viewer_html(xml, w, h)             page that renders the diagram with the diagrams.net viewer
    export_png(xml, w, h, out_png, scale=1.5)                 headless Chrome or Edge screenshot of that page
    check_xml(xml_text)                the validations of validate() for any .drawio text (see drawio_check.py)

Edge points: exit_xy and entry_xy are fractions (0..1) of the source and target bounds; pts are absolute corners so
that every segment is horizontal or vertical; lp slides the number along the edge (-1..1).
Icon names resolve through ../assets/icons/<cloud>/index.json when it exists (key, alias, name or draw.io name;
"-" and "_" are the same). A raw name ("mxgraph.aws4.lambda", "azure2/compute/Function_Apps.svg", a URL) is used
as given. An entry without a draw.io shape, or every entry when embed_icons=True, is embedded from its local SVG.
Without the index: AWS names are mxgraph.aws4 resource icons (lambda, api_gateway, s3, ...), Azure names are ICONS keys.
"""
import base64
import difflib
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
import xml.dom.minidom
from html import escape, unescape
from pathlib import Path

ICON = 78
GREY, ORANGE = "#7f7f7f", "#ED7100"
PALETTE = {
    "aws": {"navy": "#232F3E", "region": "#147EBA", "cat": {
        "compute": "#ED7100", "storage": "#7AA116", "db": "#C925D1", "net": "#8C4FFF", "integ": "#E7157B",
        "sec": "#DD344C", "mgmt": "#E7157B", "user": "#232F3E"}},
    # Azure: category colours are for borders and containers; the icons keep Microsoft's own colours.
    "azure": {"navy": "#243A5E", "region": "#0078D4", "cat": {
        "compute": "#0078D4", "storage": "#50A0E5", "db": "#3F7F3F", "net": "#5C2D91", "integ": "#B8447A",
        "sec": "#C0392B", "mgmt": "#D97706", "user": "#243A5E"}},
}
NAVY, CAT = PALETTE["aws"]["navy"], PALETTE["aws"]["cat"]
ICON_BASE = "https://app.diagrams.net/img/lib/"
ICONS = {  # Azure fallback when the icon index is missing: short name -> path under ICON_BASE
    "function_app": "azure2/compute/Function_Apps.svg", "app_service_plan": "azure2/app_services/App_Service_Plans.svg",
    "apim": "azure2/integration/API_Management_Services.svg", "cosmos_db": "azure2/databases/Azure_Cosmos_DB.svg",
    "storage_account": "azure2/storage/Storage_Accounts.svg", "key_vault": "azure2/security/Key_Vaults.svg",
    "service_bus": "mscae/Service_Bus.svg", "event_grid_topic": "azure2/integration/Event_Grid_Topics.svg",
    "front_door": "azure2/networking/Front_Doors.svg", "dns_zone": "azure2/networking/DNS_Zones.svg",
    "waf_policy": "azure2/networking/Web_Application_Firewall_Policies_WAF.svg",
    "managed_identity": "azure2/identity/Managed_Identities.svg", "external_id": "azure2/identity/External_ID.svg",
    "users": "azure2/identity/Users.svg", "log_analytics": "azure2/analytics/Log_Analytics_Workspaces.svg",
    "app_insights": "azure2/devops/Application_Insights.svg", "resource_group": "azure2/general/Resource_Groups.svg",
    "management_groups": "azure2/general/Management_Groups.svg", "subscriptions": "azure2/general/Subscriptions.svg",
    "cost_budgets": "azure2/general/Cost_Budgets.svg", "entra_groups": "azure2/identity/Groups.svg",
    "entra_id": "azure2/identity/Azure_Active_Directory.svg", "activity_log": "azure2/management_governance/Activity_Log.svg",
}
LINE_NOTE = ("Solid arrow: synchronous call. Dashed arrow: event or trust. Red: alert path. "
             "Grey dashed box: other repository or unmanaged. Orange box: stack.")
_LABEL_POS = {
    "below": "verticalLabelPosition=bottom;verticalAlign=top;align=center;labelPosition=center;",
    "above": "verticalLabelPosition=top;verticalAlign=bottom;align=center;labelPosition=center;",
    "right": "labelPosition=right;verticalLabelPosition=middle;align=left;verticalAlign=middle;spacingLeft=10;",
    "left": "labelPosition=left;verticalLabelPosition=middle;align=right;verticalAlign=middle;spacingRight=10;",
}


def _norm(name):
    return re.sub(r"[\s\-./]+", "_", str(name).strip().lower())


def _tint(colour, keep=0.07):
    return "#" + "".join(f"{round(255 - (255 - int(colour[i:i + 2], 16)) * keep):02x}" for i in (1, 3, 5))


def _plain(value):
    return unescape(re.sub(r"<[^>]+>", "", value)).strip()


class Diagram:
    def __init__(self, name, width, height, cloud="aws", embed_icons=False, icons_dir=None):
        if cloud not in PALETTE:
            raise ValueError(f"cloud must be one of {sorted(PALETTE)}")
        self.name, self.w, self.h, self.cloud, self.embed = name, width, height, cloud, embed_icons
        self.navy, self.cat = PALETTE[cloud]["navy"], PALETTE[cloud]["cat"]
        self.cells, self.numbers, self.legend_numbers, self.notes = [], [], None, []
        self._n = 1
        self._dir = Path(icons_dir) if icons_dir else Path(__file__).resolve().parent.parent / "assets" / "icons" / cloud
        self._index = self._load_index()

    # ---- icon registry ---------------------------------------------------------------------
    def _load_index(self):
        path = self._dir / "index.json"
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = data.get("icons", []) if isinstance(data, dict) else data
        entries = sorted(entries, key=lambda e: e.get("variant") == "dark")   # white canvas: dark-theme glyphs last
        index = {}
        for rank in range(3):   # keys first, then names and draw.io names, then aliases: a key is never shadowed
            for e in entries:
                dw = e.get("drawio") or ""
                names = ([e.get("key")], [e.get("name"), dw, dw.rsplit(".", 1)[-1] if dw.startswith("mxgraph.") else ""],
                         e.get("aliases") or [])[rank]
                for k in filter(None, names):
                    index.setdefault(_norm(k), e)
        return index

    def _icon_style(self, res, cat):
        raw = res.startswith(("mxgraph.", "http", "data:")) or res.endswith(".svg")
        builtin = ICONS.get(res) if self.cloud == "azure" else None
        entry = (self._index or {}).get(_norm(res)) or (self._index or {}).get(_norm(builtin or ""))
        name = None
        if entry and (self.embed or not entry.get("drawio")):
            svg = self._dir / (entry.get("file") or "?")
            if svg.is_file():
                # draw.io form: "data:image/svg+xml," + base64, WITHOUT ";base64" (";" separates style keys)
                name = "data:image/svg+xml," + base64.b64encode(svg.read_bytes()).decode("ascii")
            elif not entry.get("drawio"):
                raise ValueError(f"icon {res!r}: no draw.io shape and local file {entry.get('file')!r} not found")
            else:
                self.notes.append(f"icon {res!r}: local SVG not found, not embedded")
        if name is None:
            if raw:
                name = res
            elif entry:
                name = entry["drawio"]
            elif builtin:
                name = builtin
            elif self.cloud == "azure" or self._index is not None:
                known = sorted(set(self._index or {}) | (set(ICONS) if self.cloud == "azure" else set()))
                close = difflib.get_close_matches(_norm(res), known, n=5, cutoff=0.5)
                raise ValueError(f"unknown {self.cloud} icon {res!r}; close matches: {', '.join(close) or 'none'}")
            else:
                name = res      # AWS without the index: a raw mxgraph.aws4 resource icon name
        if name.startswith(("http", "data:")) or name.endswith(".svg"):
            return f"shape=image;image={name if name.startswith(('http', 'data:')) else ICON_BASE + name};imageAspect=0;"
        shape = name if name.startswith("mxgraph.") else "mxgraph.aws4." + name
        return (f"fillColor={self.cat.get(cat, self.navy)};strokeColor=#ffffff;dashed=0;"
                f"shape=mxgraph.aws4.resourceIcon;resIcon={shape};")

    # ---- primitives ------------------------------------------------------------------------
    def _add(self, cid, value, style, x, y, w, h, vertex=True):
        self.cells.append(
            f'<mxCell id="{cid}" value="{escape(str(value).replace(chr(10), "<br>"), quote=True)}" style="{style}" '
            f'vertex="1" parent="1"><mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" as="geometry"/></mxCell>')

    def box(self, cid, x, y, w, h, label="", fill="none", stroke=None, dashed=False, sw=2,
            valign="top", align="left", fs=14, bold=True, fcolor=None, arc=2, extra=""):
        st = (f"rounded=1;arcSize={arc};whiteSpace=wrap;html=1;fillColor={fill};strokeColor={stroke or self.navy};"
              f"strokeWidth={sw};dashed={1 if dashed else 0};verticalAlign={valign};align={align};"
              f"fontSize={fs};fontStyle={1 if bold else 0};fontColor={fcolor or self.navy};spacingLeft=14;"
              f"spacingRight=14;spacingTop=8;spacingBottom=8;{extra}")
        self._add(cid, label, st, x, y, w, h)

    def text(self, cid, x, y, w, h, label, fs=13, align="left", fcolor=None, bold=False):
        st = (f"text;html=1;whiteSpace=wrap;overflow=hidden;verticalAlign=top;align={align};"
              f"fontSize={fs};fontColor={fcolor or self.navy};fontStyle={1 if bold else 0};spacing=0;")
        self._add(cid, label, st, x, y, w, h)

    def icon(self, cid, cx, cy, res, cat, label, lab="below", size=ICON):
        st = (f"sketch=0;outlineConnect=0;html=1;whiteSpace=nowrap;aspect=fixed;fontSize=13;fontColor={self.navy};"
              f"{self._icon_style(res, cat)}{_LABEL_POS[lab]}")
        self._add(cid, label, st, cx - size // 2, cy - size // 2, size, size)

    def edge(self, src, dst, exit_, entry, pts=(), num=None, dashed=False, color=None, lp=0.0, kind=None):
        kinds = {"call": (0, None, ""), "event": (1, None, ""), "trust": (1, None, ""),
                 "alert": (1, self.cat["sec"], ""), "replication": (1, None, "dashPattern=1 4;"),
                 "control": (1, ORANGE, ""), "external": (1, GREY, "")}
        k_dash, k_color, k_extra = kinds[kind] if kind else (int(bool(dashed)), None, "")
        if num == "auto":
            num = max(self.numbers, default=0) + 1
        if num is not None:
            self.numbers.append(int(num))
        # short fractions: long digit runs look like account identifiers to data-loss scanners
        exit_, entry = (tuple(round(v, 4) for v in p) for p in (exit_, entry))
        st = ("edgeStyle=none;rounded=0;html=1;endArrow=block;endFill=1;strokeWidth=2.5;"
              f"strokeColor={color or k_color or self.navy};dashed={k_dash};{k_extra}"
              f"exitX={exit_[0]};exitY={exit_[1]};exitDx=0;exitDy=0;"
              f"entryX={entry[0]};entryY={entry[1]};entryDx=0;entryDy=0;labelBackgroundColor=#ffffff;"
              f"labelBorderColor={self.navy};fontStyle=1;fontSize=14;fontColor={self.navy};")
        geo = f'<mxGeometry x="{lp}" relative="1" as="geometry">' if lp else '<mxGeometry relative="1" as="geometry">'
        if pts:
            geo += '<Array as="points">' + "".join(f'<mxPoint x="{x}" y="{y}"/>' for x, y in pts) + "</Array>"
        self._n += 1
        self.cells.append(
            f'<mxCell id="e{self._n}" value="{"" if num is None else num}" style="{st}" edge="1" parent="1" '
            f'source="{src}" target="{dst}">{geo}</mxGeometry></mxCell>')
        return num

    # ---- house helpers ---------------------------------------------------------------------
    def title_bar(self, text, subtitle="", draft="", x=40, y=20, h=60):
        """Navy title bar; draft="spec 001" appends "DRAFT - spec 001". Returns the y below the title block."""
        self.box("title", x, y, self.w - 2 * x, h, f"{text} (DRAFT - {draft})" if draft else text, fill=self.navy,
                 stroke=self.navy, fcolor="#ffffff", fs=22, valign="middle")
        if subtitle:
            self.text("subtitle", x + 14, y + h + 8, self.w - 2 * x - 28, 24, subtitle, fs=14)
        return y + h + (40 if subtitle else 10)

    def container(self, cid, x, y, w, h, label, kind="stack", title="top", **kw):
        c, region = self.cat, PALETTE[self.cloud]["region"]
        styles = {
            "account": dict(stroke=self.navy, sw=3, fs=15),
            "tenant": dict(stroke=c["sec"], sw=3, fs=16),
            "management_group": dict(stroke=c["mgmt"], fs=14),
            "subscription": dict(fill=_tint(region, 0.04), stroke=c["compute"], fs=15),
            "region": dict(fill=_tint(region, 0.05), stroke=region, fs=16),
            "resource_group": dict(fill="#ffffff", stroke=c["storage"], fs=14),
            "vpc": dict(fill="#ffffff", stroke=c["net"], fs=13),
            "subnet": dict(fill=_tint(c["net"], 0.04), stroke=c["net"], sw=1, fs=13),
            "stack": dict(fill="#ffffff", stroke=ORANGE, fs=13),
            "band": dict(fill="#ffffff", stroke=c["mgmt"], fs=13),
            "external": dict(fill="#fafafa", stroke=GREY, dashed=True, fs=13),
        }
        if kind not in styles:
            raise ValueError(f"container kind must be one of {sorted(styles)}")
        self.box(cid, x, y, w, h, label, **{**styles[kind], "valign": title, **kw})

    def lane(self, cid, y, h, label, tint="mgmt", x=40, label_w=240):
        """Swimlane across the canvas with its label box on the left. Returns the stroke colour for its nodes."""
        stroke = tint[1] if isinstance(tint, (tuple, list)) else self.cat.get(tint, tint)
        fill = tint[0] if isinstance(tint, (tuple, list)) else _tint(stroke)
        self.box(cid, x, y, self.w - 2 * x, h, "", fill=fill, stroke=stroke, sw=1)
        self.box(cid + "_label", x + 20, y + (h - 100) / 2, label_w, 100, label, fill="#ffffff", stroke=stroke,
                 valign="middle", align="center", fs=15)
        return stroke

    def node(self, cid, x, y, w, h, title, role="", stroke=None, dashed=False, fill="#ffffff"):
        """Text-only box of a layers diagram: bold name and a one-line role."""
        self.box(cid, x, y, w, h, f"<b>{title}</b>" + (f"<br>{role}" if role else ""), fill=fill, stroke=stroke,
                 dashed=dashed, valign="middle", align="center", bold=False, fs=14)

    def legend(self, x, y, w, items, notes="", title="Legend and notes", fs=15, semantics=True):
        """Numbered legend in two columns sized to its text. items: [(number | (numbers) | None, text)], None for
        a heading. notes: text or list of lines; the line semantics are appended. Returns the y below the box."""
        col_w = (w - 90) / 2
        per_line = max(20, int(col_w / (fs * 0.5)))

        def rows(col):   # estimated text rows of a list of legend lines
            return sum(max(1, -(-len(_plain(s)) // per_line)) + s.count("<br>") for s in col)

        lines, self.legend_numbers = [], []
        for nums, txt in items:
            nums = [] if nums is None else [nums] if isinstance(nums, int) else list(nums)
            self.legend_numbers += nums
            lines.append(" ".join(f"[{n}]" for n in nums) + " " + txt if nums else f"<br><b>{txt}</b>")
        notes = ([notes] if isinstance(notes, str) and notes else list(notes or [])) + ([LINE_NOTE] if semantics else [])
        notes = ["<br><b>Notes</b>"] + notes if notes else []
        cut = next((i for i in range(1, len(lines)) if rows(lines[:i]) >= rows(lines[i:] + notes)), len(lines))
        cols = [lines[:cut], lines[cut:] + notes]
        for col in cols:
            if col and col[0].startswith("<br>"):
                col[0] = col[0][4:]
        h = int(60 + max(rows(cols[0]), rows(cols[1]), 1) * fs * 1.3 + 20)
        self.box("legend", x, y, w, h, title, fill="#f8fafc", stroke=self.navy, fs=16)
        self.text("legend_left", x + 30, y + 50, col_w, h - 60, "<br>".join(cols[0]), fs=fs)
        self.text("legend_right", x + 60 + col_w, y + 50, col_w, h - 60, "<br>".join(cols[1]), fs=fs)
        return y + h

    # ---- output ----------------------------------------------------------------------------
    def xml(self):
        name = escape(self.name, quote=True)
        raw = (
            f'<mxfile host="app.diagrams.net"><diagram id="{name}" name="{name}">'
            f'<mxGraphModel dx="{self.w}" dy="{self.h}" grid="1" gridSize="10" guides="1" tooltips="1" connect="1" '
            f'arrows="1" fold="1" page="1" pageScale="1" pageWidth="{self.w}" pageHeight="{self.h}" '
            f'background="#ffffff" math="0" shadow="0"><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
            f'{"".join(self.cells)}</root></mxGraphModel></diagram></mxfile>')
        xml.dom.minidom.parseString(raw.encode("utf-8"))  # verify it parses
        return raw

    def validate(self):
        """Findings of check_xml on this diagram, with the legend numbers registered by legend()."""
        return check_xml(self.xml(), legend=self.legend_numbers) + [("WARN", "icon", n) for n in self.notes]

    def write(self, docs_dir, base_name, png=False, html_dir=None, scale=1.5, strict=True):
        """Validate and write <base_name>.drawio (+ viewer page, + PNG when png is True or a path). ERROR findings
        raise unless strict=False. Returns the findings."""
        text, findings = self.xml(), self.validate()
        for level, code, msg in findings:
            print(f"{level:5} {code:8} {msg}".encode("ascii", "backslashreplace").decode("ascii"))
        if strict and any(f[0] == "ERROR" for f in findings):
            raise ValueError(f"{base_name}: validation errors, nothing written")
        Path(docs_dir).mkdir(parents=True, exist_ok=True)
        (Path(docs_dir) / f"{base_name}.drawio").write_bytes(text.replace("\r\n", "\n").encode("utf-8"))
        if html_dir:
            Path(html_dir).mkdir(parents=True, exist_ok=True)
            (Path(html_dir) / f"{base_name}.html").write_bytes(viewer_html(text, self.w, self.h).encode("utf-8"))
        if png:
            export_png(text, self.w, self.h, Path(docs_dir) / f"{base_name}.png" if png is True else png, scale)
        return findings


# ---- validation of any .drawio text ----------------------------------------------------------
_BR = re.compile(r"<br\s*/?>|\n", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
_DIGITS12 = re.compile(r"(?<!\d)\d{12}(?!\d)")
MARKERS = {"DRAFT": re.compile(r"\bDRAFT\b"), "spec NNN": re.compile(r"\bspec \d{3}\b", re.I),
           "new": re.compile(r"\bnew\b", re.I)}


def _num(node, attr):
    try:
        return float(node.getAttribute(attr) or 0) if node else 0.0
    except ValueError:
        return 0.0


def check_xml(xml_text, legend=None, markers=True):
    """Checks a .drawio text. Returns [(level, code, message)]. legend: numbers registered by Diagram.legend();
    when None they are read from the cells that look like a legend ("[n] text" or "n Text" lines)."""
    try:
        dom = xml.dom.minidom.parseString(xml_text.encode("utf-8"))
    except Exception as exc:  # expat errors
        return [("ERROR", "xml", f"not well-formed: {exc}")]
    models = dom.getElementsByTagName("mxGraphModel")
    if not models:
        return [("ERROR", "xml", "no mxGraphModel element (compressed file? use drawio_check.py)")]
    out = [(level, code, (f"page {n}: " if len(models) > 1 else "") + msg)
           for n, model in enumerate(models, 1) for level, code, msg in _check_model(model, legend, markers)]
    stray = len(_DIGITS12.findall(re.sub(r'(value|label)="[^"]*"', "", xml_text)))
    if stray:
        out.append(("WARN", "privacy", f"{stray} 12-digit run(s) outside labels (round the edge fractions)"))
    return out


def _check_model(model, legend, markers):
    out, cells, order = [], {}, []
    add = lambda level, code, msg: out.append((level, code, msg))   # noqa: E731
    for c in model.getElementsByTagName("mxCell"):
        holder = c.parentNode if c.parentNode.nodeName in ("object", "UserObject") else c
        geo = next((g for g in c.childNodes if g.nodeName == "mxGeometry"), None)
        cell = {"id": holder.getAttribute("id"), "value": holder.getAttribute("label" if holder is not c else "value"),
                "style": dict(p.split("=", 1) if "=" in p else (p, "") for p in c.getAttribute("style").split(";") if p),
                "edge": c.getAttribute("edge") == "1", "vertex": c.getAttribute("vertex") == "1",
                "parent": c.getAttribute("parent"), "src": c.getAttribute("source"), "dst": c.getAttribute("target"),
                "x": _num(geo, "x"), "y": _num(geo, "y"), "w": _num(geo, "width"), "h": _num(geo, "height"),
                "pts": [(_num(p, "x"), _num(p, "y")) for a in (geo.childNodes if geo else ()) if a.nodeName == "Array"
                        and a.getAttribute("as") == "points" for p in a.getElementsByTagName("mxPoint")]}
        if cell["id"] in cells:
            add("ERROR", "id", f"duplicate id {cell['id']!r}")
        cells[cell["id"]] = cell
        order.append(cell)

    def origin(c):   # absolute position of a vertex (children are relative to their parent vertex)
        p = cells.get(c["parent"])
        px, py = origin(p) if p and p["vertex"] and p is not c else (0, 0)
        return px + c["x"], py + c["y"]

    vertices, edges = [c for c in order if c["vertex"]], [c for c in order if c["edge"]]
    for c in vertices:
        c["ax"], c["ay"] = origin(c)
    # edge endpoints, arrow numbers against the legend
    arrows = {int(_plain(v["value"])) for v in vertices + edges if _plain(v["value"]).isdigit()
              and (v["edge"] or cells.get(v["parent"], {}).get("edge"))}
    for e in edges:
        for end, word in (("src", "source"), ("dst", "target")):
            if not e[end]:
                add("WARN", "edge", f"edge {e['id']!r} has no {word} cell")
            elif e[end] not in cells:
                add("ERROR", "edge", f"edge {e['id']!r} points to missing cell {e[end]!r}")
    if legend is None:
        found = []   # per cell: numbers written "[n]" and numbers that start a line ("4 text", "8, 9 text")
        for v in vertices:
            lines = [_plain(s) for s in _BR.split(v["value"])]
            bare = [m.group(1) for s in lines for m in [re.match(r"(\d{1,2}(\s*,\s*\d{1,2})*)[.)]?\s+\S", s)] if m]
            found.append(({int(n) for s in lines for n in re.findall(r"\[(\d{1,3})\]", s)},
                          {int(n) for b in bare for n in re.findall(r"\d+", b)}))
        if any(len(br) >= 2 or len(bare) >= 3 for br, bare in found):
            legend = set().union(*(br | (bare if len(bare) >= 3 else set()) for br, bare in found))
    if legend is None:
        if arrows:
            add("WARN", "legend", f"{len(arrows)} numbered arrows but no legend cell found")
    else:
        if arrows - set(legend):
            add("ERROR", "legend", f"arrow numbers missing in the legend: {sorted(arrows - set(legend))}")
        if set(legend) - arrows:
            add("ERROR", "legend", f"legend numbers without an arrow: {sorted(set(legend) - arrows)}")
    # icons: label lines and overlaps
    icons = [v for v in vertices if max(v["w"], v["h"]) <= 130
             and (v["style"].get("shape", "").startswith("mxgraph.aws4") or v["style"].get("shape") == "image")]
    for v in icons:
        lines = [_plain(s) for s in _BR.split(v["value"]) if _plain(s)]
        long_ = [s for s in lines if len(s) > 24]
        if long_:
            add("WARN", "label", f"icon {v['id']!r}: line over 24 characters ({len(long_[0])}): {long_[0]!r}")
        if len(lines) > 2:
            add("WARN", "label", f"icon {v['id']!r}: {len(lines)} label lines (two at most)")
    for i, a in enumerate(icons):
        for b in icons[i + 1:]:
            if (a["ax"] < b["ax"] + b["w"] and b["ax"] < a["ax"] + a["w"]
                    and a["ay"] < b["ay"] + b["h"] and b["ay"] < a["ay"] + a["h"]):
                add("WARN", "overlap", f"icons {a['id']!r} and {b['id']!r} overlap")
    # arrows: orthogonal segments that never run across an icon
    for e in edges:
        s, t, st = cells.get(e["src"]), cells.get(e["dst"]), e["style"]
        if not (s and t and s["vertex"] and t["vertex"] and "exitX" in st and "entryX" in st):
            continue
        try:
            path = ([(s["ax"] + float(st["exitX"]) * s["w"], s["ay"] + float(st.get("exitY", 0.5)) * s["h"])] + e["pts"]
                    + [(t["ax"] + float(st["entryX"]) * t["w"], t["ay"] + float(st.get("entryY", 0.5)) * t["h"])])
        except ValueError:
            continue
        label = _plain(e["value"]) or e["id"]
        for (x1, y1), (x2, y2) in zip(path, path[1:]):
            if abs(x1 - x2) > 2 and abs(y1 - y2) > 2:
                add("WARN", "arrow", f"arrow {label}: segment ({x1:g},{y1:g})-({x2:g},{y2:g}) is not orthogonal")
            for v in icons:
                if (v is not s and v is not t and min(x1, x2) < v["ax"] + v["w"] - 2 and max(x1, x2) > v["ax"] + 2
                        and min(y1, y2) < v["ay"] + v["h"] - 2 and max(y1, y2) > v["ay"] + 2):
                    add("WARN", "arrow", f"arrow {label} runs across icon {v['id']!r}")
    width = _num(model, "pageWidth")
    if width and not 2400 <= width <= 3000:
        add("WARN", "canvas", f"canvas width {width:g} px is outside 2400-3000")
    # privacy and status markers (labels only)
    marks = {}
    for c in order:
        text = _plain(c["value"])
        if _DIGITS12.search(text):
            add("ERROR", "privacy", f"cell {c['id']!r}: 12-digit number in a label (account identifier?)")
        if _EMAIL.search(text):
            add("ERROR", "privacy", f"cell {c['id']!r}: email address in a label")
        for name, rx in MARKERS.items():
            if rx.search(text):
                marks.setdefault(name, []).append(c["id"])
    for name, ids in marks.items() if markers else ():
        add("INFO", "marker", f"{name!r} in {len(ids)} cell(s): {', '.join(ids[:6])}{' ...' if len(ids) > 6 else ''}")
    return out


# ---- viewer page and PNG export --------------------------------------------------------------
VIEWER_JS = "https://viewer.diagrams.net/js/viewer-static.min.js"


def viewer_html(xml_text, w, h):
    cfg = json.dumps({"highlight": "#0000ff", "nav": False, "resize": True, "toolbar": "", "xml": xml_text})
    return (
        "<!doctype html><html><head><meta charset='utf-8'><style>html,body{margin:0;background:#fff}</style></head><body>"
        f"<div class='mxgraph' style='width:{w}px;height:{h}px' data-mxgraph='{escape(cfg, quote=True)}'></div>"
        f"<script src='{VIEWER_JS}'></script></body></html>")


def find_browser():
    """Path of a Chromium-based browser (Chrome, Edge, Chromium) or None. DRAWIO_BROWSER overrides the search."""
    roots = [os.environ.get(v) for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    names = [os.environ.get("DRAWIO_BROWSER")]
    names += [str(Path(r) / p) for p in (r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe")
              for r in roots if r]
    names += [f"/Applications/{a}.app/Contents/MacOS/{a}" for a in ("Google Chrome", "Microsoft Edge", "Chromium")]
    names += ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "chrome", "msedge"]
    return next((n if os.path.isfile(n) else shutil.which(n) for n in names if n and (os.path.isfile(n) or shutil.which(n))),
                None)


def export_png(xml_text, w, h, out_png, scale=1.5):
    """Render the diagram with the diagrams.net viewer in a headless browser and write out_png. The page loads the
    viewer script (and remote icon images) from the network; the diagram data stays on this machine. Raises
    RuntimeError when no browser is found, the viewer host is unreachable or no image is written."""
    browser = find_browser()
    if browser is None:
        raise RuntimeError("no Chrome, Edge or Chromium found (set DRAWIO_BROWSER); export by hand: File > Export as > PNG")
    try:
        urllib.request.urlopen(urllib.request.Request(VIEWER_JS, method="HEAD"), timeout=15).close()
    except urllib.error.HTTPError:
        pass
    except Exception as exc:
        if "CERTIFICATE" not in str(exc).upper():   # a private CA still lets the browser through
            raise RuntimeError(f"viewer.diagrams.net is not reachable ({exc}); the PNG export needs the network") from exc
    out = Path(out_png).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        page, shot = Path(tmp) / "diagram.html", Path(tmp) / "diagram.png"
        page.write_bytes(viewer_html(xml_text, w, h).encode("utf-8"))
        run = subprocess.run(
            [browser, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
             f"--user-data-dir={Path(tmp) / 'profile'}", f"--window-size={w},{h + 60}",
             f"--force-device-scale-factor={scale}", "--virtual-time-budget=15000", f"--screenshot={shot}",
             page.as_uri()], capture_output=True, timeout=180)
        if not shot.is_file() or shot.stat().st_size < 5000:
            raise RuntimeError(f"the browser wrote no usable image (exit {run.returncode}): "
                               f"{run.stderr.decode('utf-8', 'replace')[-300:]}")
        shutil.copyfile(shot, out)
    print("png written", out)
    return out
