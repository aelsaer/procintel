"""Conservative table candidates retaining source rows and page coordinates."""
from __future__ import annotations

import re


def delimited_tables(text: str) -> list[dict]:
    rows = []
    result = []
    for line in [*text.splitlines(), '']:
        cells = [cell.strip() for cell in re.split(r'\t+|\s{2,}|\s*\|\s*', line.strip().strip('|'))]
        if len(cells) >= 2 and all(cells):
            if rows and len(cells) != len(rows[0]):
                if len(rows) >= 3:
                    result.append({'rows': rows, 'method': 'DELIMITED_TEXT', 'confidence': 0.7})
                rows = []
            rows.append(cells)
        else:
            if len(rows) >= 3:
                result.append({'rows': rows, 'method': 'DELIMITED_TEXT', 'confidence': 0.7})
            rows = []
    return result


def geometry_tables(text_page) -> list[dict]:
    """Rebuild rows from PDF character boxes; retain bounding boxes for review."""
    lines: dict[int, list[tuple]] = {}
    for index in range(min(text_page.count_chars(), 50000)):
        char = text_page.get_text_range(index, 1)
        if not char.strip():
            continue
        left, bottom, right, top = text_page.get_charbox(index)
        if right <= left or top <= bottom:
            continue
        y = round((bottom + top) / 2 / 3)
        lines.setdefault(y, []).append((left, bottom, right, top, char))
    rows = []
    boxes = []
    for y in sorted(lines, reverse=True):
        chars = sorted(lines[y])
        cells = ['']
        previous_right = chars[0][0]
        for left, bottom, right, top, char in chars:
            gap = left - previous_right
            if gap > 14:
                cells.append('')
            elif gap > 1.5 and cells[-1]:
                cells[-1] += ' '
            cells[-1] += char
            previous_right = right
        rows.append(cells)
        boxes.append([min(c[0] for c in chars), min(c[1] for c in chars),
                      max(c[2] for c in chars), max(c[3] for c in chars)])
    results = []
    start = 0
    while start < len(rows):
        end = start + 1
        while end < len(rows) and len(rows[end]) == len(rows[start]):
            end += 1
        if len(rows[start]) >= 2 and end - start >= 3:
            results.append({'rows': rows[start:end], 'row_boxes': boxes[start:end],
                            'method': 'PDF_COORDINATES', 'confidence': 0.75})
        start = end
    return results


def table_passages(tables: list[dict]) -> list[str]:
    passages = []
    for table in tables:
        rows = table.get('rows', [])
        if not rows:
            continue
        header = rows[0]
        for row in rows[1:]:
            if len(row) == len(header):
                passages.append('; '.join(f'{name}: {value}' for name, value in zip(header, row, strict=True)))
    return passages
