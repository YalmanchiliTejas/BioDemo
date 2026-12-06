"""Human-readable audit summary. JSON carries the full verification package."""
from datetime import datetime
from io import BytesIO
from xml.sax.saxutils import escape


def render_pdf(package: dict) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

    output = BytesIO()
    document = SimpleDocTemplate(output, title="Sievance diagnostic audit",
                                 topMargin=0.7 * inch, bottomMargin=0.7 * inch,
                                 leftMargin=0.62 * inch, rightMargin=0.62 * inch)
    styles = getSampleStyleSheet()
    styles["Title"].textColor = colors.HexColor("#163e40")
    styles["Title"].alignment = 0
    styles.add(ParagraphStyle("AuditCell", parent=styles["BodyText"], fontSize=8, leading=11, wordWrap="CJK"))
    styles.add(ParagraphStyle("AuditHeader", parent=styles["AuditCell"], textColor=colors.white, fontName="Helvetica-Bold"))
    styles.add(ParagraphStyle("AuditNumber", parent=styles["AuditCell"], alignment=TA_RIGHT))
    policy, chain = package["policy"], package["audit_chain"]

    def p(text, style="BodyText"):
        return Paragraph(escape(str(text)), styles[style])

    story = [p("Diagnostic validation support", "Title"),
             p(f"{policy['site_label']} / {policy['product_label']}"),
             p(f"Policy {policy['policy_version']} · audit integrity {chain['integrity'].lower()}"),
             p("Review copy. The JSON package contains source rows, full hashes and signature bindings."),
             Spacer(1, 12)]
    packet = package["evidence_packet"]
    if packet:
        story.extend([p(f"Batch {packet['batch_label']}", "Heading2"),
                      p(packet["qualification_status"].replace("_", " ").capitalize())])
        for line in packet["draft"]:
            story.append(p(f"{line['text']} [{', '.join(line['citation_ids'])}]"))
        story.append(Spacer(1, 10))
    story.append(p("Audit events", "Heading2"))
    rows = [[p(label, "AuditHeader") for label in ("No.", "Recorded (UTC)", "Event", "Entry hash")]]
    for row in chain["entries"]:
        timestamp = datetime.fromisoformat(row["timestamp_utc"]).strftime("%Y-%m-%d %H:%M:%S")
        action = row["action"].replace("_", " ").capitalize().replace("Qa ", "QA ").replace(" qa ", " QA ")
        rows.append([p(row["sequence"], "AuditNumber"), p(timestamp, "AuditCell"),
                     p(action, "AuditCell"),
                     p(row["entry_sha256"], "AuditCell")])
    if len(rows) > 1:
        table = LongTable(rows, colWidths=[30, 126, 120, document.width - 276], repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#163e40")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#edf4f4")]),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ]))
        story.append(table)
    else:
        story.append(p("No events have been recorded for this scope."))

    def footer(canvas, doc):
        canvas.setFont("Helvetica", 9)
        canvas.setFillColor(colors.HexColor("#405859"))
        canvas.drawString(document.leftMargin, 0.45 * inch, "Sievance  /  Review copy")
        canvas.drawRightString(doc.pagesize[0] - document.rightMargin, 0.45 * inch, str(doc.page))

    document.build(story, onFirstPage=footer, onLaterPages=footer)
    return output.getvalue()
