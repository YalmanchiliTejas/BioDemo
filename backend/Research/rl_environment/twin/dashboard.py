"""Render a self-contained HTML view of a benchmark report."""

from html import escape


METRICS = (
    ('success', 'Accepted', 'percent'),
    ('tfat_seconds', 'TFAT', 'seconds'),
    ('construction_seconds', 'Construction', 'seconds'),
    ('human_minutes', 'Engineering labor', 'minutes'),
    ('estimated_onboarding_usd', 'Onboarding cost', 'dollars'),
    ('historical_runs', 'Fitting runs used', 'count'),
    ('nrmse', 'Forecast NRMSE', 'score'),
    ('generalisation_nrmse', 'Unseen regime NRMSE', 'score'),
    ('reward_gap', 'Proxy minus audit reward', 'score'),
)


def _number(value: float | None, unit: str) -> str:
    if value is None:
        return '—'
    if unit == 'percent':
        return f'{value:.0%}'
    if unit == 'seconds':
        return f'{value:.3f} s'
    if unit == 'minutes':
        return f'{value:.2f} min'
    if unit == 'dollars':
        return f'${value:.6f}'
    if unit == 'count':
        return f'{value:.1f}'
    return f'{value:.3f}'


def render(report: dict) -> str:
    headers = ''.join(f'<th scope="col">{label}</th>' for _, label, _ in METRICS)
    rows, details = [], []
    for baseline in report['baselines']:
        name = escape(baseline['label'])
        if not baseline['trials']:
            rows.append(f'<tr><th scope="row">{name}</th><td class="unavailable" colspan="{len(METRICS)}">'
                        f'{escape(baseline["availability"])}</td></tr>')
            continue
        cells = []
        for field, _, unit in METRICS:
            stats = baseline['summary'][field]
            number = _number(stats['mean'], unit)
            bounds = stats['ci95']
            confidence = (f'<small>{_number(bounds[0], unit)} to {_number(bounds[1], unit)}</small>'
                          if bounds is not None else '')
            cells.append(f'<td>{number}{confidence}</td>')
        rows.append(f'<tr><th scope="row">{name}</th>{"".join(cells)}</tr>')
        items = []
        for trial in baseline['trials']:
            issues = [*trial['acceptance_failures']]
            if trial['construction_error']:
                issues.append(trial['construction_error'])
            outcome = 'Accepted' if trial['efficiency']['successful_construction'] else 'Failed acceptance'
            issue_text = ' · '.join(escape(str(issue)) for issue in issues)
            nrmse = _number((trial['evaluation'] or {}).get('nrmse'), 'score')
            items.append(f'<li><strong>Seed {trial["seed"]} · {outcome}</strong>'
                         f'<span>Final NRMSE {nrmse}</span>{f"<small>{issue_text}</small>" if issue_text else ""}</li>')
        details.append(f'<details><summary>{name}</summary><ul>{"".join(items)}</ul></details>')

    seed_count = len(report['configuration']['seeds'])
    return f'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sievance twin benchmark</title>
<style>
:root {{ color-scheme: light; font-family: ui-sans-serif, system-ui, sans-serif; color: #182b35; background: #f4f7f7; }}
body {{ margin: 0; }}
main {{ max-width: 1480px; margin: auto; padding: clamp(1.25rem, 4vw, 4rem); }}
header {{ border-top: 4px solid #14786a; padding-top: 1rem; }}
h1 {{ font-size: clamp(2rem, 4vw, 3.3rem); line-height: 1.05; margin: 0.35rem 0 0.8rem; letter-spacing: -0.04em; }}
h2 {{ font-size: 1.2rem; margin: 1.75rem 0 0.65rem; }}
p {{ color: #425762; max-width: 77ch; line-height: 1.5; }}
.table {{ overflow-x: auto; border: 1px solid #b9cbce; border-radius: 0.6rem; background: white; }}
table {{ border-collapse: collapse; text-align: left; width: 100%; font-variant-numeric: tabular-nums; }}
th, td {{ padding: 0.8rem; border-bottom: 1px solid #e2e9eb; vertical-align: top; }}
thead {{ background: #e3eeec; font-size: 0.82rem; }}
tbody th {{ min-width: 9rem; }}
td {{ min-width: 5rem; white-space: nowrap; }}
small {{ display: block; color: #4f626a; margin-top: 0.24rem; }}
.unavailable {{ white-space: normal; color: #4f626a; }}
details {{ background: white; border: 1px solid #cbd9db; border-radius: 0.35rem; margin: 0.5rem 0; }}
summary {{ padding: 0.8rem; cursor: pointer; font-weight: 600; }}
li {{ padding-bottom: 0.55rem; }}
li span {{ margin-left: 0.75rem; }}
:focus-visible {{ outline: 3px solid #14786a; outline-offset: 2px; }}
</style>
</head>
<body><main>
<header><h1>Digital twin benchmark</h1><p>Synthetic thermal equipment · {seed_count} independent benchmark seeds</p></header>
<section aria-labelledby="comparison"><h2 id="comparison">Baseline comparison</h2>
<p>Numbers are means. The smaller values below them are 95% intervals across seeds. TFAT uses accepted runs. Both NRMSE columns use unseen equipment. Dashes indicate unavailable measurements.</p>
<div class="table" role="region" aria-label="Scrollable baseline results" tabindex="0"><table>
<thead><tr><th scope="col">Approach</th>{headers}</tr></thead><tbody>{"".join(rows)}</tbody>
</table></div></section>
<section aria-labelledby="trials"><h2 id="trials">Trial outcomes</h2>{"".join(details)}</section>
</main></body></html>'''
