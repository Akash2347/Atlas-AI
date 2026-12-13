"""Run the original smoke assertions with real typed interfaces in isolation."""
from pathlib import Path
import subprocess
import sys

PROGRAM = """from agent.reasoning import deterministic_planner as planner
from agent.verification.plan_verifier import verify_plan

def schema(cols, **metadata):
    return {"sql": {"databases": {"db": {"dialect": "mssql", "relationships": [],
        "tables": {"restaurant_sales": {"columns": cols, **metadata}}}}}, "excel": {}}

cols = {'InvoiceID': {'type': 'integer', 'pk': True, 'nullable': False},
        'OrderDate': {'type': 'date', 'nullable': False},
        'Amount': {'type': 'number'}}
q = 'Show me the first 10 records from the restaurant sales data'
p = planner.resolve_deterministic(q, schema(cols), mode='exploratory')
assert p.plan is not None and p.plan.mode == 'exploratory'
assert p.plan.nodes[-1].limit == 10
assert verify_plan(p.plan, schema(cols), q)[0].verified
assert [x.expression.name for x in p.plan.nodes[-1].order_by] == ['InvoiceID']
assert 'does not imply chronological' in p.ordering_summary

cols2 = {'A': {'type': 'integer', 'pk': True, 'nullable': False}, 'B': {'type': 'integer', 'nullable': False}}
s = schema(cols2, unique_constraints=[{'column_names': ['B']}])
p = planner.resolve_deterministic(q, s, mode='exploratory')
assert [x.expression.name for x in p.plan.nodes[-1].order_by] == ['A']

cols3 = {'X': {'type': 'integer'}, 'Y': {'type': 'string'}}
p = planner.resolve_deterministic(q, schema(cols3), mode='exploratory')
assert p.plan is not None and p.plan.nodes[-1].order_by == []
assert 'no guaranteed order' in p.ordering_summary
assert planner.resolve_deterministic(q, schema(cols3), mode='strict').plan.mode == 'exploratory'
assert planner.resolve_deterministic(q.replace('first', 'last'), schema(cols3), mode='exploratory').questions

q_explicit = 'Show me the first 10 records from restaurant_sales sorted by OrderDate'
p = planner.resolve_deterministic(q_explicit, schema(cols), mode='exploratory')
assert [x.expression.name for x in p.plan.nodes[-1].order_by] == ['OrderDate', 'InvoiceID']

q_count = 'How many records are in restaurant_sales?'
p = planner.resolve_deterministic(q_count, schema(cols), mode='exploratory')
assert p.plan.nodes[-1].kind == 'aggregate'

q_compound = 'Show me the first 10 records from restaurant_sales where Amount > 100'
p = planner.resolve_deterministic(q_compound, schema(cols), mode='exploratory')
assert p.plan is None  # must not silently discard the filter

print('PASS: primary key, multiple keys, unordered preview, strict mode, last, explicit ordering, count, constraints')
"""


def test_preview_planning_smoke():
    result = subprocess.run([sys.executable, "-c", PROGRAM], cwd=Path(__file__).resolve().parents[1], text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
