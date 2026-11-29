"""Guard: the word "contract" does not creep back into a sentence a person reads.

Lockwire calls the file a "lockfile" (docs/words.md). This parses every .py file under
src/lockwire to a syntax tree, collects each string constant that contains "contract" in any
case, takes out what is allowed to say it (the groups below), and fails if the word is left.
Docstrings are skipped by position in the tree: a docstring is not a message. So are the
old wordings in the `_OLD_WORDS` table of checks.py (the input side of each pair): finding
texts released versions stored must still match there. A replacement that says it is not skipped.
"""

import ast
import re
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "src"

# Each group: why the word stays, then the patterns that are taken out of a string before the
# check. A pattern is a name or one whole sentence, never a file.
ALLOWED: list[tuple[str, list[str]]] = [
    (
        "names and keys, not sentences: identifiers with an underscore (contract_sha, "
        "check_contract, UNTRUSTED_CONTRACT_TEXT), the --contract option, the served command "
        "contract-at, the file name contract.yaml, the Contract class and its type tags, the "
        "CONTRACT usage placeholder, the contract: key of a workflow file, the bare argument "
        "and source name. The class is allowed only as a type path (schema.Contract, "
        "Contract.model) or alone, never as the first word of a sentence",
        [
            r"(?i)\b(?=\w*_)\w*contract\w*\b",
            r"--contract\b",
            r"\bcontract-at\b",
            r"\bcontract\.yaml\b",
            r"\bschema\.Contract(?:\.\w+)*\b",
            r"\bContract\.\w+(?:\.\w+)*\b",
            r"^Contract$",
            r"<contract>",
            r"(?m)^ +contract: lockwire\.yaml$",
            r"^\(\?m\)\^\\s\*contract:\.\*\$$",
            r"\bcontract\.model\b",
            r"\(no contract line\)",
            r"\(contract section 3\.2\)",
            r"^contract: $",
            r"^`contract` or `path`$",
            r"^contract$",
        ],
    ),
    (
        "text sent to a model (agent tool and argument descriptions, the untrusted-text fence): "
        "left as the agent reads it",
        [
            r"written by the contract's author, not by lockwire\.",
            r"Path to the lockwire\.yaml contract, relative to the server's cwd\.",
            r"SHA-256 of the contract bytes you read;",
            r"Where to write the upgraded contract \(must be free\)\.",
            r"A device model id already in the contract\.",
            r"The declared value's path in the contract\.",
        ],
    ),
    (
        "the tagline, the owner's own phrase",
        [r"physical-assumption contract for robots"],
    ),
]

HOW_TO_FIX = (
    'Say "lockfile" in a sentence a person reads. If the word is a name, a key or text a '
    "model reads, add it to the right group in tests/test_contract_word.py with its reason."
)


def _docstrings(tree: ast.AST) -> set[int]:
    found = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            first = body[0] if body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                found.add(id(first.value))
    return found


def _old_words_inputs(tree: ast.AST) -> set[int]:
    """Ids of the string constants on the input side of each pair in `_OLD_WORDS`."""
    found = set()
    for node in ast.walk(tree):
        target = node.targets[0] if isinstance(node, ast.Assign) else getattr(node, "target", None)
        value = getattr(node, "value", None)
        if (
            isinstance(target, ast.Name)
            and target.id == "_OLD_WORDS"
            and isinstance(value, ast.Tuple)
        ):
            for pair in value.elts:
                if isinstance(pair, ast.Tuple) and pair.elts:
                    found |= {id(c) for c in ast.walk(pair.elts[0])}
    return found


def leftovers(root: Path, groups: list[tuple[str, list[str]]]) -> list[str]:
    """`file:line: text` for every string under root still saying contract after the groups."""
    patterns = [re.compile(p) for _, ps in groups for p in ps]
    bad = []
    for file in sorted(root.rglob("*.py")):
        tree = ast.parse(file.read_text(encoding="utf-8"))
        skip = _docstrings(tree)
        if file.relative_to(root) == Path("checks.py"):
            skip |= _old_words_inputs(tree)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            if id(node) in skip or "contract" not in node.value.lower():
                continue
            rest = node.value
            for p in patterns:
                rest = p.sub(" ", rest)
            if "contract" in rest.lower():
                bad.append(f"{file.relative_to(root.parent)}:{node.lineno}: {node.value[:80]!r}")
    return bad


def test_no_contract_word_in_free_sentences():
    bad = leftovers(SRC / "lockwire", ALLOWED)
    assert not bad, HOW_TO_FIX + "\n" + "\n".join(bad)


BREAK_INS = [
    'x = "the model has a part the contract has not named"',
    'x = "Contract changed since you opened it"',
    'x = "this contract: not found"',
    'x = f"the contract is {y}"',
    'x = "contract_sha is set but the contract is stale"',
    'x = "joints not recorded in this contract: re-run init to record them"',
    'x = "a four-bar whose joint axes the contract does not record,"',
    'x = "relative path, no contract base dir: "',
    'x = "Contract.model is set but the Contract is stale"',
]


@pytest.mark.parametrize("source", BREAK_INS)
def test_the_guard_catches_the_word(tmp_path, source):
    (tmp_path / "m.py").write_text(
        '"""A contract in a docstring is fine."""\nok = "contract_sha"\n' + source + "\n"
    )
    (only,) = leftovers(tmp_path, ALLOWED)
    assert ":3: " in only


def test_the_guard_allows_old_wordings_only_inside_the_old_words_table(tmp_path):
    old = 'r"^model file (.+): relative path, no contract base dir: "'
    (tmp_path / "checks.py").write_text(
        f'_OLD_WORDS = (\n    (re.compile({old}), "no lockfile base dir: "),\n)\n'
    )
    assert leftovers(tmp_path, ALLOWED) == []
    (tmp_path / "checks.py").write_text(
        f'_OLD_WORDS = (\n    (re.compile({old}), "no contract base dir: "),\n)\n'
    )
    (only,) = leftovers(tmp_path, ALLOWED)
    assert only.endswith("'no contract base dir: '")
    (tmp_path / "checks.py").write_text(f"x = ({old})\n")
    assert len(leftovers(tmp_path, ALLOWED)) == 1
