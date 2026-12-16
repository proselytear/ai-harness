"""Автономный HTML для локального ревью. Содержит код кандидата."""

from html import escape

from .text import BY_TASK, SOURCES, title, explanation, metrics, versions


STYLE = """
*{box-sizing:border-box}
body{background:#f4f6f7;color:#142d37;font:16px/1.48 system-ui,sans-serif;margin:0}
main,header>div{max-width:1072px;margin:auto;padding:24px}
header{background:#12333d;color:white;border-top:5px solid #62cba8}
header>div,.line{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:12px}
header strong{color:#aeefda}header span{font-size:14px}
h1,h2,p{margin:0}h1{font-size:clamp(28px,5vw,41px);letter-spacing:-.04em}
h2{font-size:21px;margin:26px 0 12px}
code,.mono,pre,dd{font:14px/1.55 ui-monospace,Menlo,Consolas,monospace}
code,.mono,.muted,dt{color:#445e6a}
.muted,dt{font-size:14px}
dt{overflow-wrap:anywhere}
dd{color:#18343d;margin:6px 0 0;overflow-wrap:anywhere}
.status{padding:9px 16px;border-radius:5px;font-weight:bold}
.PASS{color:#006147}.FAIL{color:#9e291c}.ERROR{color:#814000}
.status.PASS,.plus{background:#d8f6e8}
.status.FAIL,tr.FAIL,.minus{background:#ffebe7}
.status.ERROR{background:#ffefcf}
.line+p{margin:6px 0}
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:1px;background:#d6e0e3}
.box,.grid{border:1px solid #d6e0e3;border-radius:9px;overflow:hidden}
.box,.grid>div{padding:14px 16px;background:white}
.grid dd{font:600 19px/1.3 system-ui,sans-serif;font-variant-numeric:tabular-nums}
table{width:100%;border-collapse:collapse;table-layout:fixed;font-size:14px;background:white}
td,th{padding:10px 12px;text-align:left;overflow-wrap:anywhere;vertical-align:top}
th{background:#e7eef0}td{border-bottom:1px solid #dfe7ea}
th:last-child{width:6em}td code{display:block;font-size:12px}
tbody tr:last-child td{border:none}
pre{margin:0;white-space:pre-wrap;overflow-wrap:anywhere;tab-size:4}
pre span{display:block;padding:0 12px;min-height:1.55em}
.diff{padding:10px 0}
.plus{color:#084a35}.minus{color:#8c2619}.hunk{color:#144d8b;background:#e8f1fb}
details{margin-top:16px}
summary{cursor:pointer;font-weight:600}
.hashes dt{margin-top:10px}
@media(max-width:700px){
  main,header>div{padding:16px}.grid{grid-template-columns:repeat(2,minmax(0,1fr))}
  .box,.grid>div,td,th{padding:10px}.diff{padding:8px 0}
  thead{position:absolute;clip-path:inset(100%)}
  table,tbody{display:block}
  tr{display:grid;grid-template-columns:1fr 1fr;border-bottom:1px solid #dfe7ea}
  td{border:none;min-width:0}td:first-child{grid-column:1/3;grid-row:1;padding-right:64px}
  td:last-child{grid-column:2/3;grid-row:1;text-align:right}
  td:nth-child(2)::before,td:nth-child(3)::before{display:block;font-size:12px;color:#445e6a}
  td:nth-child(2)::before{content:"Ожидалось"}td:nth-child(3)::before{content:"Получено"}
}
"""


def diff_html(patch):
    lines = []
    for line in patch.decode("utf-8", errors="replace").splitlines():
        style = {"+": "plus", "-": "minus", "@": "hunk"}.get(line[:1], "")
        lines.append(f'<span class="{style}">{escape(line)}</span>')
    if not lines:
        return '<p class="muted">Изменений нет.</p>'
    return '<pre class="box diff">' + "".join(lines) + "</pre>"


def checks_html(rows, labels):
    if not rows:
        return '<p class="muted">Результатов внешней проверки нет.</p>'
    parts = ['<div class="checks"><table><thead><tr><th>Проверка</th><th>Ожидалось</th>'
             '<th>Получено</th><th>Итог</th></tr></thead><tbody>']
    for row in sorted(rows, key=lambda item: item["passed"]):
        name = row["id"]
        result = "PASS" if row["passed"] else "FAIL"
        parts.append(f'<tr class="{result}"><td>{labels[name]}<code>{escape(name)}</code></td>'
                     f'<td>{escape(row["expected"])}</td><td>{escape(row["actual"])}</td>'
                     f'<td><b>{result}</b></td></tr>')
    return "".join(parts) + "</tbody></table></div>"


def html_report(record, data, patch):
    status = data["status"]
    measures = "".join(f"<div><dt>{label}</dt><dd>{value}</dd></div>"
                       for label, value in metrics(data))
    details = [
        ("Запуск", "run_id"), ("Приложение", "app_commit"), ("Стенд", "harness_commit"),
        ("SHA-256 профиля", "profile_sha256"), ("SHA-256 патча", "patch_sha256"),
    ]
    hashes = "".join(f"<dt>{label}</dt><dd>{escape(record[key])}</dd>"
                     for label, key in details if record.get(key))
    return f"""<!doctype html>
<html lang="ru"><head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title(data)} · {status} · Локальный отчёт</title>
<style>{STYLE}</style></head>
<body><header><div><strong>Локальный отчёт</strong>
<span>Здесь может быть исходный код. Для публикации проверьте файлы в public/.</span></div></header>
<main><p class="muted">{SOURCES[data['adapter']]} · {versions(data)}</p>
<div class="line"><h1>{title(data)}</h1><span class="status {status}">{status} / {data['reason']}</span></div>
<p>{explanation(data)}</p>
<dl class="grid">{measures}</dl>
<h2>Приёмка</h2>{checks_html(record['checks'], BY_TASK[data['task_id']])}
<h2>Изменения кода</h2>{diff_html(patch)}
<details class="box"><summary>Версии и контрольные суммы</summary>
<dl class="hashes">{hashes}</dl></details>
</main></body></html>
"""
