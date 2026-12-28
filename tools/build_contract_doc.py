"""Build docs/api-contract.md from docs/api-contract.template.md.

The template holds the prose; ``{{example:NAME}}`` is filled with real engine output from
``tests/contract_examples.py`` and ``{{rules_table}}`` with the built-in rules. Edit the template,
never the generated file, then run, from the project folder:

    python3 -B tools/build_contract_doc.py

``tests/test_contract.py`` fails if docs/api-contract.md is not exactly what this script makes.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "docs" / "api-contract.template.md"
OUTPUT = ROOT / "docs" / "api-contract.md"


def build_text() -> str:
    sys.path.insert(0, str(ROOT))
    from tests.contract_examples import render_examples, rules_table

    examples = render_examples()
    text = TEMPLATE.read_text(encoding="utf-8")
    text = re.sub(
        r"\{\{example:([a-z-]+)\}\}", lambda m: "```json\n" + examples[m.group(1)] + "\n```", text)
    text = text.replace("{{rules_table}}", rules_table())
    if "{{" in text:
        raise SystemExit("unfilled placeholder in the contract template")
    return text


def main() -> None:
    text = build_text()
    OUTPUT.write_text(text, encoding="utf-8")
    print("wrote", OUTPUT.relative_to(ROOT), len(text.splitlines()), "lines")


if __name__ == "__main__":
    main()
