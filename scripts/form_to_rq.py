# -*- coding: utf-8 -*-
"""Give points to every student who submitted a CS 490 team survey.

Writes the score into the first empty column of each reading-quiz sheet,
fills in the "Points possible" and "Class participation %" rows, and saves
a *_column_only.csv (just the new column) next to the originals.
Pass --xlsx to also save the full sheet as *_updated.xlsx.
"""

import argparse
import re
from pathlib import Path

import pandas as pd

# =========================================================================
# CONFIGURATION: change the paths
# =========================================================================
BASE_DIR = Path(__file__).resolve().parent

FORM_PATH = BASE_DIR / 'CS 490 Panel Question Submission Form (au26) (Responses) - Form Responses 1.csv'
TARGETS = {
    'Dale': BASE_DIR / '490 Reading Quiz (au26) - 490 au26 (Dale).csv',
    'Kellogg': BASE_DIR / '490 Reading Quiz (au26) - 490 au26 (Kellogg).csv',
}

COLUMN_TITLE = 'Software Engineer Panel Question'
POINTS = 4

UCID_RE = re.compile(r'^[a-z]+\d*$')


def read_sheet(path):
    # Read everything as text so existing scores aren't turned into floats
    # ("4" -> "4.0") and blank cells stay blank.
    return pd.read_csv(path, dtype=str, keep_default_na=False)


NUM_RE = re.compile(r'^-?\d+(\.\d+)?$')
PCT_RE = re.compile(r'^-?\d+(\.\d+)?%$')


def write_xlsx(df, path, new_col, sheet_title):
    """Save df as .xlsx with numbers/percentages as real values.

    The new column's participation % is a formula, so it updates if a score is edited.
    """
    # Imported here so openpyxl is only needed when --xlsx is used.
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = sheet_title[:31]
    font, bold = Font(name='Arial'), Font(name='Arial', bold=True)

    headers = ['' if str(c).startswith('Unnamed:') else c for c in df.columns]
    for j, h in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=j, value=h or None)
        cell.font = bold
        cell.alignment = Alignment(wrap_text=True, vertical='top')

    for i, row in enumerate(df.itertuples(index=False), start=2):
        for j, v in enumerate(row, start=1):
            if v == '':
                continue
            cell = ws.cell(row=i, column=j)
            if PCT_RE.match(v):
                cell.value = float(v[:-1]) / 100
                cell.number_format = '0.00%'
            elif NUM_RE.match(v):
                cell.value = float(v) if '.' in v else int(v)
            else:
                cell.value = v
            cell.font = font

    # Participation % for the new column = submitters / enrolled students.
    names = list(df['Name'].str.strip())
    if 'Class participation %' in names and 'enrolled students' in names:
        pct_row = names.index('Class participation %') + 2
        enrolled_row = names.index('enrolled students') + 2
        first_student = names.index('Points possible') + 3
        L = get_column_letter(list(df.columns).index(new_col) + 1)
        c = ws[f'{L}{pct_row}']
        c.value = f'=COUNT({L}{first_student}:{L}{enrolled_row - 1})/$B${enrolled_row}'
        c.number_format = '0.00%'
        c.font = font

    ws.column_dimensions['A'].width = 26
    for j in range(2, len(headers) + 1):
        ws.column_dimensions[get_column_letter(j)].width = 12
    ws.freeze_panes = 'C2'
    wb.save(path)


def write_sheet(df, path):
    # Restore blank headers that pandas renamed to "Unnamed: N".
    df = df.rename(columns=lambda c: '' if str(c).startswith('Unnamed:') else c)
    df.to_csv(path, index=False, lineterminator='\r\n')  # match the Sheets export


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--xlsx', action='store_true',
                        help='also save the full updated sheet as *_updated.xlsx')
    args = parser.parse_args()

    df_form = read_sheet(FORM_PATH)
    submitted = set(
        df_form['Email Address'].str.split('@').str[0].str.strip().str.lower()
    ) - {''}
    print(f"{len(submitted)} unique survey submitters")

    all_ucids = set()

    for section, path in TARGETS.items():
        df = read_sheet(path)
        ucid = df['UCID'].str.strip().str.lower()
        name = df['Name'].str.strip()

        # Student rows: real UCID and a real name (skips header/summary rows).
        is_student = ucid.str.match(UCID_RE) & (name != '') & (name != 'enrolled students')
        all_ucids |= set(ucid[is_student])

        # Put the score in the first unused column instead of appending a new one.
        # (Spare columns still show "0.00%" in the participation row, so ignore that row.)
        not_pct_row = name != 'Class participation %'
        empty_cols = [c for c in df.columns
                      if c.startswith('Unnamed:') and (df.loc[not_pct_row, c] == '').all()]
        if not empty_cols:
            raise RuntimeError(f"No empty column left in {path.name}")
        col = empty_cols[0]
        df = df.rename(columns={col: COLUMN_TITLE})
        col = COLUMN_TITLE

        got_points = is_student & ucid.isin(submitted)
        df.loc[got_points, col] = str(POINTS)

        # Summary rows
        df.loc[name == 'Points possible', col] = str(POINTS)
        enrolled_row = df.loc[name == 'enrolled students', 'UCID']
        if not enrolled_row.empty and enrolled_row.iloc[0].isdigit():
            pct = got_points.sum() / int(enrolled_row.iloc[0]) * 100
            df.loc[name == 'Class participation %', col] = f"{pct:.2f}%"

        out_path = path.with_name(f"490_Reading_Quiz_{section}_column_only.csv")
        # CSV holds only the new column, row-aligned with the original sheet for pasting.
        write_sheet(df[[col]], out_path)
        outputs = [out_path.name]
        if args.xlsx:
            xlsx_path = path.with_name(f"490_Reading_Quiz_{section}_updated.xlsx")
            write_xlsx(df, xlsx_path, col, f"490 au26 ({section})")
            outputs.append(xlsx_path.name)
        print(f"{section}: {got_points.sum()}/{is_student.sum()} students got {POINTS} points -> {', '.join(outputs)}")

    unmatched = sorted(submitted - all_ucids)
    if unmatched:
        print(f"WARNING: submitters not found in either roster: {', '.join(unmatched)}")


if __name__ == '__main__':
    main()
