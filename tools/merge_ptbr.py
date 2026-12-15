#!/usr/bin/env python3
"""Safely apply MASBrasil display-string translations to the iOS MAS tree.

Run after tools/prepare.py and before Ren'Py compilation. The script compares
three inputs: the MAS source pinned by mas.lock, the PT-BR source tree, and the
prepared iOS tree. It transfers only visible Ren'Py strings whose surrounding
code signature matches in all three versions; labels, variables, expressions,
paths, controls, and other code always come from the prepared iOS tree.
DDLC-only .rpy files absent from MAS are skipped because the app expects the
player's own DDLC .rpa archives instead.
"""

from __future__ import print_function

import argparse
import difflib
import os
import re
import subprocess
import sys
from pathlib import Path

# String literal scanner for Python/Ren'Py single-line quoted strings.
STRING_RE = re.compile(r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*' ''', re.X)
# Compare every Ren'Py interpolation and text tag exactly before accepting a
# translation (including [player], [mas_device_name], {w}, {fast}, {i}, etc.).
PLACEHOLDER_RE = re.compile(r"\[[^\]\r\n]+\]|\{/?[A-Za-z][^{}]*\}")

DIALOGUE_RE = re.compile(
    r"^\s*(?:m|n|s|mc|extend)(?:\s+[A-Za-z0-9_]+)?\s+['\"]"
)
MENU_CHOICE_RE = re.compile(r"^\s*['\"][^'\"]*['\"]\s*:\s*(?:#.*)?$")
UI_STRING_RE = re.compile(
    r"^\s*(?:text\s|textbutton\s|button\s|label\s*=|prompt\s*=|"
    r"title\s*=|caption\s*=|tooltip\s*=|confirm\s*=|"
    r"_[ \t]*\(|.*\bprompt\s*=)"
)


def signature(line):
    """Normalize code shape while ignoring quoted contents/comments/spacing."""
    without_strings = STRING_RE.sub("<STR>", line)
    without_comment = without_strings.split("#", 1)[0]
    return "".join(without_comment.split())


def meaningful_lines(text):
    lines = text.splitlines(keepends=True)
    indices, signatures = [], []
    for index, line in enumerate(lines):
        sig = signature(line)
        if sig:
            indices.append(index)
            signatures.append(sig)
    return lines, indices, signatures


def align_lines(left_text, right_text):
    """Map equal code-shape lines in right_text back to left_text indices."""
    _, left_indices, left_sigs = meaningful_lines(left_text)
    _, right_indices, right_sigs = meaningful_lines(right_text)
    matcher = difflib.SequenceMatcher(None, left_sigs, right_sigs, autojunk=False)
    mapping = {}
    for a, b, size in matcher.get_matching_blocks():
        for offset in range(size):
            mapping[left_indices[a + offset]] = right_indices[b + offset]
    return mapping


def is_display_string_line(line):
    return bool(
        DIALOGUE_RE.match(line)
        or MENU_CHOICE_RE.match(line)
        or UI_STRING_RE.match(line)
    )


def literals(line):
    return [match.group(0) for match in STRING_RE.finditer(line)]


def replace_literals(target_line, source_literals):
    """Replace only string tokens in a target line; preserve all surrounding code."""
    iterator = iter(source_literals)
    return STRING_RE.sub(lambda _m: next(iterator), target_line)


def base_blob(mas_root, relative):
    path = "Monika After Story/game/" + relative.as_posix()
    result = subprocess.run(
        ["git", "-C", str(mas_root), "show", "HEAD:" + path],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    if result.returncode:
        return None
    return result.stdout.decode("utf-8")


def merge_file(base_text, ptbr_text, ios_text):
    """Return iOS source with only safe, shape-matched PT-BR literals applied."""
    base_lines, _, _ = meaningful_lines(base_text)
    ptbr_lines, _, _ = meaningful_lines(ptbr_text)
    ios_lines, _, _ = meaningful_lines(ios_text)
    base_to_ptbr = align_lines(base_text, ptbr_text)
    base_to_ios = align_lines(base_text, ios_text)

    changes = 0
    skipped = {"shape": 0, "literal_count": 0, "placeholder": 0, "ios_literal": 0}
    for base_index, ptbr_index in base_to_ptbr.items():
        ios_index = base_to_ios.get(base_index)
        if ios_index is None:
            skipped["shape"] += 1
            continue
        original = base_lines[base_index]
        translated = ptbr_lines[ptbr_index]
        current = ios_lines[ios_index]

        # The script syntax and visible-string position must be identical in
        # the original, translation, and prepared iOS file.
        if not (signature(original) == signature(translated) == signature(current)):
            skipped["shape"] += 1
            continue
        if not is_display_string_line(original):
            continue
        old_literals, new_literals, current_literals = (
            literals(original), literals(translated), literals(current)
        )
        if not old_literals or len(old_literals) != len(new_literals) or len(old_literals) != len(current_literals):
            skipped["literal_count"] += 1
            continue
        if any(PLACEHOLDER_RE.findall(old) != PLACEHOLDER_RE.findall(new)
               for old, new in zip(old_literals, new_literals)):
            skipped["placeholder"] += 1
            continue

        # A port may intentionally change text on an otherwise identical line
        # (for example, the platform/app name). Only translate slots which
        # still contain the upstream MAS literal; keep all other iOS literals.
        replacements = list(current_literals)
        applied = False
        for slot, (old, new, cur) in enumerate(
            zip(old_literals, new_literals, current_literals)
        ):
            if old == new:
                continue
            if PLACEHOLDER_RE.findall(old) != PLACEHOLDER_RE.findall(cur):
                skipped["placeholder"] += 1
                continue
            if cur == old:
                replacements[slot] = new
                applied = True
            else:
                skipped["ios_literal"] += 1
        updated = replace_literals(current, replacements) if applied else current
        if updated != current:
            ios_lines[ios_index] = updated
            changes += 1

    return "".join(ios_lines), changes, skipped


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--translation", required=True,
                    help="diretório Tradução/game no clone MASBrasil")
    ap.add_argument("--mas-project", required=True,
                    help="pasta do projeto MAS, por exemplo 'mas/Monika After Story'")
    args = ap.parse_args()

    translation_root = Path(args.translation).resolve()
    project_root = Path(args.mas_project).resolve()
    game_root = project_root / "game"
    mas_root = project_root.parent
    if not translation_root.is_dir():
        ap.error("diretório da tradução não existe: {}".format(translation_root))
    if not game_root.is_dir():
        ap.error("pasta game do MAS não existe: {}".format(game_root))
    if not (mas_root / ".git").exists():
        ap.error("checkout Git do MAS não encontrado em {}; base pinada não disponível".format(mas_root))

    translated_count = 0
    analyzed_count = 0
    changed_files = []
    skipped_ddlc = []
    reports = []

    for source in sorted(translation_root.rglob("*.rpy")):
        if not source.is_file():
            continue
        relative = source.relative_to(translation_root)
        base = base_blob(mas_root, relative)
        if base is None:
            # Base-DDLC scripts are delivered in the user's archives, not as
            # compiled source in this MAS-only project.
            skipped_ddlc.append(relative.as_posix())
            continue
        target = game_root.joinpath(*relative.parts)
        if not target.is_file():
            raise RuntimeError("arquivo correspondente do MAS ausente: {}".format(target))

        ptbr = source.read_text(encoding="utf-8")
        ios = target.read_text(encoding="utf-8")
        analyzed_count += 1
        result, count, skipped = merge_file(base, ptbr, ios)
        if "<<<<<<<" in result or ">>>>>>>" in result:
            raise RuntimeError("marcador de conflito encontrado no resultado de {}".format(relative))
        target.write_text(result, encoding="utf-8", newline="")
        translated_count += count
        if count:
            changed_files.append((relative.as_posix(), count))
        if any(skipped.values()):
            reports.append((relative.as_posix(), skipped))

    print("Merge PT-BR aplicado sem substituir linhas de código do port.")
    print("  Scripts MAS analisados: {}".format(analyzed_count))
    print("  Literais visíveis traduzidos: {}".format(translated_count))
    print("  Arquivos DDLC ignorados (não estão no MAS): {}".format(len(skipped_ddlc)))
    print("Arquivos com traduções aplicadas:")
    for name, count in changed_files:
        print("  + game/{} ({} literal(is))".format(name, count))
    print("Itens não aplicados por divergência de estrutura/tags ou por serem código:")
    for name, reasons in reports:
        total = sum(reasons.values())
        print("  ! game/{} ({} linha(s) protegida(s), motivos: {})".format(
            name, total, ", ".join("{}={}".format(k, v) for k, v in reasons.items() if v)
        ))

    # Make a concise summary available in the GitHub Actions run UI.
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as summary:
            summary.write("## Integração MASBrasil PT-BR\n\n")
            summary.write("- Arquivos MAS analisados: {}\n- Literais visíveis traduzidos: {}\n- Scripts DDLC ignorados: {}\n\n".format(
                analyzed_count, translated_count, len(skipped_ddlc)
            ))
            if reports:
                summary.write("Linhas protegidas para preservar estrutura/código/tags:\n")
                for name, reasons in reports:
                    summary.write("- `game/{}`: {}\n".format(name, reasons))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, UnicodeError, RuntimeError, ValueError) as exc:
        print("ERRO: {}".format(exc), file=sys.stderr)
        sys.exit(1)
