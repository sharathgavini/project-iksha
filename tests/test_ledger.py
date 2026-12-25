import copy
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import check_ledger  # noqa: E402

LEDGER = json.loads((REPO / ".iksha/tasks.json").read_text(encoding="utf-8"))
REQUIREMENTS = (REPO / "requirements.md").read_text(encoding="utf-8")


def broken(change):
    ledger = copy.deepcopy(LEDGER)
    change({task["id"]: task for task in ledger["tasks"]}, ledger)
    return " ".join(check_ledger.problems(ledger, REQUIREMENTS))


def test_committed_ledger_is_valid():
    assert check_ledger.main() == 0


def test_validator_detects_damage():
    assert "I05" in broken(lambda t, l: l["tasks"].remove(t["I05"]))
    assert "cycle" in broken(lambda t, l: t["I01.1"]["depends_on"].append("C04.2"))
    assert "not unique" in broken(lambda t, l: l["tasks"].append(copy.deepcopy(t["I02"])))
    assert "done before" in broken(lambda t, l: t["I04"].update(status="done", evidence=["x"]))
    assert "differs" in broken(lambda t, l: t["C03"].update(depends_on=[]))
