"""出力：Excel（議事録の索引・対応事項一覧）と、対応事項のメール通知。"""

import io
import os
import smtplib
from email.message import EmailMessage

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

HEADER_FILL = PatternFill("solid", fgColor="DDEBF7")


def _sheet(wb: Workbook, title: str, headers: list[str], rows: list[list], widths: list[int], first: bool = False):
    ws = wb.active if first else wb.create_sheet()
    ws.title = title
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = HEADER_FILL
    for row in rows:
        ws.append(row)
    for i, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = width
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions


def build_excel(minutes: list[dict], tasks: list[dict], estimates: list[dict] = ()) -> bytes:
    wb = Workbook()
    _sheet(wb, "議事録インデックス",
           ["会議名", "開催日", "表題", "議題", "決定事項", "要約", "元ファイル"],
           [[m["meeting_name"], m["meeting_date"], m["title"], "\n".join(m["agenda"]), "\n".join(m["decisions"]),
             m["summary"], m["file_name"]]
            for m in minutes],
           [14, 12, 24, 40, 40, 60, 24], first=True)
    _sheet(wb, "対応事項",
           ["状態", "期限", "担当者", "内容", "会議", "通知日時"],
           [["完了" if t["status"] == "done" else "未完了", t["due_date"], t["assignee"], t["description"],
             f'{t["meeting_title"]}（{t["meeting_date"]}）', t["notified_at"]] for t in tasks],
           [8, 12, 14, 60, 30, 20])
    if estimates:
        _sheet(wb, "見積書",
               ["工事名", "業者", "見積日", "税込合計（円）", "税抜合計（円）", "工期", "保証", "別途・含まないもの", "元ファイル"],
               [[e["meeting_name"], e["title"], e["meeting_date"], e["details"].get("total_with_tax") or None,
                 e["details"].get("total_without_tax") or None, e["details"].get("period", ""),
                 e["details"].get("warranty", ""), e["details"].get("exclusions", ""), e["file_name"]]
                for e in estimates],
               [20, 20, 12, 14, 14, 18, 20, 40, 24])
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


# ---------------------------------------------------------------- AI が作った下書き（議事録案・議案書案・引継ぎ書）の Word 出力

DOCX_NOTES = {
    "draft": "【議事録案（下書き）】理事長を含む3名の確認と、署名人の署名を経て正式な議事録になります。",
    "agenda": "【議案書（案）】AI が作った下書きです。理事長が確認・修正してから、開催日の2週間前までに配布してください。",
    "handover": "【引継ぎ書】AI が議事録・対応事項・資料から作った下書きです。内容を確認・補足してから引き継いでください。",
}


def build_docx(document: dict) -> bytes:
    """AI が作った下書きを Word にする。確認・修正・印刷のため。"""
    from docx import Document
    doc = Document()
    doc.add_paragraph(DOCX_NOTES.get(document["kind"], ""))
    for line in document["full_text"].splitlines():
        text = line.strip().replace("**", "")
        if not text:
            continue
        if text.startswith("#"):
            level = min(len(text) - len(text.lstrip("#")), 3)
            doc.add_heading(text.lstrip("#").strip(), level=level)
        elif text.startswith(("- ", "* ")):
            doc.add_paragraph(text[2:], style="List Bullet")
        else:
            doc.add_paragraph(text)
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


# ---------------------------------------------------------------- メール通知（Gmail の SMTP・アプリパスワード）

def mail_configured() -> bool:
    return bool(os.getenv("GMAIL_ADDRESS") and os.getenv("GMAIL_APP_PASSWORD"))


def task_mail(task: dict) -> tuple[str, str]:
    """通知メールの件名と本文を作る。"""
    subject = f"【理事会の対応事項】{task['description'][:30]}"
    body = (
        f"{task['assignee']} 様\n\n"
        f"{task['meeting_title']}（{task['meeting_date']}）で、次の対応事項の担当になりました。\n\n"
        f"・内容：{task['description']}\n"
        f"・期限：{task['due_date'] or '未定'}\n\n"
        "対応が終わったら、理事会アプリで「完了」にしてください。\n"
        "（このメールは AI理事長 から自動で送信しています）\n"
    )
    return subject, body


def progress_mail(assignee: str, tasks: list[dict]) -> tuple[str, str]:
    """担当者に、未完了の作業の進み具合を尋ねるメールの件名と本文を作る。"""
    lines = [f"・{t['description']}\n　（期限：{t['due_date'] or '未定'}／{t['meeting_title']}で決定）" for t in tasks]
    subject = f"【理事会】担当の作業の進み具合を教えてください（{len(tasks)}件）"
    body = (
        f"{assignee} 様\n\n"
        "理事会で決議した作業のうち、次のものが未完了になっています。\n"
        "それぞれの進み具合（完了・対応中・困っていること）を、このメールへの返信で教えてください。\n\n"
        + "\n".join(lines)
        + "\n\n終わっているものがあれば、理事会アプリで「完了」にしていただいても結構です。\n"
        "（このメールは AI理事長 から送信しています）\n"
    )
    return subject, body


def send_mail(to: str, subject: str, body: str) -> None:
    sender = os.environ["GMAIL_ADDRESS"]
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = to
    message.set_content(body)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as smtp:
        smtp.login(sender, os.environ["GMAIL_APP_PASSWORD"])
        smtp.send_message(message)


# ---------------------------------------------------------------- 予算案（総会）

def _yen(n) -> str:
    return "［要確認］" if n is None else f"{n:,} 円"


def budget_text(title: str, budget: dict) -> str:
    """予算案を、画面表示と AI に渡す資料のための文章にする。"""
    lines = [f"# {title}", "※ AI が作った下書きです。金額は理事会・監事が確認・修正してください。"]
    for section in budget["sections"]:
        lines.append(f"\n# {section['name']}")
        totals = {}
        for side in ("収入", "支出"):
            items = [l for l in section["lines"] if l["side"] == side]
            if not items:
                continue
            lines.append(f"［{side}］")
            for l in items:
                lines.append(f"- {l['account']}：予算案 {_yen(l['proposed'])}（前年度予算 {_yen(l['previous_budget'])}"
                             f"／前年度実績 {_yen(l['current_estimate'])}）　根拠：{l['basis']}")
            known = [l["proposed"] for l in items if l["proposed"] is not None]
            totals[side] = sum(known)
            missing = len(items) - len(known)
            lines.append(f"  {side}合計（予算案）：{totals[side]:,} 円" + (f"（［要確認］{missing}科目を除く）" if missing else ""))
        if "収入" in totals and "支出" in totals:
            lines.append(f"  収支差額：{totals['収入'] - totals['支出']:,} 円")
    if budget.get("notes"):
        lines.append("\n# 確認してほしい点")
        lines += [f"- {n}" for n in budget["notes"]]
    return "\n".join(lines)


def build_budget_xlsx(title: str, budget: dict) -> bytes:
    """予算案を Excel にする。合計・増減・収支差額は式にして、金額を直すと計算し直されるようにする。"""
    wb = Workbook()
    wb.remove(wb.active)
    money = "#,##0"
    headers = ["区分", "科目", "前年度予算", "前年度実績（見込み）", "予算案", "増減（予算案−前年度予算）", "根拠"]
    for section in budget["sections"]:
        ws = wb.create_sheet(section["name"][:31])
        ws.append([f"{title}　{section['name']}"])
        ws["A1"].font = Font(bold=True, size=13)
        ws.append(["※ AI が作った下書きです。黄色の［要確認］の欄は資料から決められなかった金額です。"])
        ws.append(headers)
        for cell in ws[3]:
            cell.font = Font(bold=True)
            cell.fill = HEADER_FILL
        total_rows = {}
        for side in ("収入", "支出"):
            items = [l for l in section["lines"] if l["side"] == side]
            if not items:
                continue
            first = ws.max_row + 1
            for l in items:
                ws.append([side, l["account"], l["previous_budget"], l["current_estimate"], l["proposed"], None, l["basis"]])
                r = ws.max_row
                ws[f"F{r}"] = f'=IF(OR(C{r}="",E{r}=""),"",E{r}-C{r})'
                if l["proposed"] is None:
                    ws[f"E{r}"].fill = PatternFill("solid", fgColor="FFF2CC")
            last = ws.max_row
            ws.append([f"{side}合計", "", f"=SUM(C{first}:C{last})", f"=SUM(D{first}:D{last})", f"=SUM(E{first}:E{last})",
                       f"=E{last + 1}-C{last + 1}", ""])
            total_rows[side] = ws.max_row
            for cell in ws[ws.max_row]:
                cell.font = Font(bold=True)
        if len(total_rows) == 2:
            i, o = total_rows["収入"], total_rows["支出"]
            ws.append(["収支差額", "", f"=C{i}-C{o}", f"=D{i}-D{o}", f"=E{i}-E{o}", "", ""])
            for cell in ws[ws.max_row]:
                cell.font = Font(bold=True)
        for row in ws.iter_rows(min_row=4):
            for cell in row[2:6]:
                cell.number_format = money
            row[6].alignment = Alignment(wrap_text=True, vertical="top")
        for col, width in zip("ABCDEFG", [10, 28, 16, 18, 16, 22, 50]):
            ws.column_dimensions[col].width = width
        ws.freeze_panes = "C4"
    if budget.get("notes"):
        ws = wb.create_sheet("確認してほしい点")
        ws.column_dimensions["A"].width = 100
        for n in budget["notes"]:
            ws.append([n])
            ws.cell(ws.max_row, 1).alignment = Alignment(wrap_text=True)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
