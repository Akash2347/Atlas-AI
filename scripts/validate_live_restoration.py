"""Live authenticated HTTP tests with disposable fixtures and independent oracles.

All dataset-specific vocabulary in this file is TEST DATA, never production
planning logic. No existing source rows are changed. Real Ollama is not mocked.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sqlite3
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import httpx
from scripts.live_test_plan import applicable_cases

DIRECTORY = ROOT / "artifacts" / "live-restoration"
BASE = "http://127.0.0.1:8765"


def prepare():
    DIRECTORY.mkdir(parents=True, exist_ok=True)
    path = DIRECTORY / "restaurant-fixture.db"
    if path.exists():
        return path
    now = date.today()
    absolute_month = now.year * 12 + now.month - 1
    dates = [date((absolute_month - delta) // 12, (absolute_month - delta) % 12 + 1, 10).isoformat() for delta in (2, 1, 0)]
    with sqlite3.connect(path) as db:
        db.executescript('''
          PRAGMA foreign_keys=ON;
          CREATE TABLE Restaurants (restaurant_id INTEGER PRIMARY KEY, restaurant_name TEXT NOT NULL, city TEXT NOT NULL, location TEXT NOT NULL UNIQUE);
          CREATE TABLE RestaurantSales (sale_id INTEGER PRIMARY KEY, restaurant_id INTEGER NOT NULL REFERENCES Restaurants(restaurant_id), sold_at DATE NOT NULL, net_amount REAL);
          CREATE TABLE CustomerReviews (review_id INTEGER PRIMARY KEY, restaurant_id INTEGER NOT NULL REFERENCES Restaurants(restaurant_id), recorded_at DATE NOT NULL, customer_score REAL);
        ''')
        for identifier in range(1, 19):
            db.execute("INSERT INTO Restaurants VALUES (?,?,?,?)", (identifier, f"Venue {identifier:02}", ["Cedar", "Harbor", "Summit"][identifier % 3], f"Block {identifier:02}"))
            if identifier <= 16:
                for month, when in enumerate(dates):
                    amount = identifier * 100 + month * (20 if identifier % 2 else -15)
                    db.execute("INSERT INTO RestaurantSales(restaurant_id,sold_at,net_amount) VALUES (?,?,?)", (identifier, when, amount))
            if identifier < 18:
                for month, when in enumerate(dates):
                    for j in range(40 if identifier % 3 == 0 else 3):
                        score = round(3.4 + identifier * .07 + month * (-.1 if identifier % 2 else .1), 3)
                        db.execute("INSERT INTO CustomerReviews(restaurant_id,recorded_at,customer_score) VALUES (?,?,?)", (identifier, when, None if j == 0 and identifier == 3 else score))
    return path


DEFINITIONS = {
    "customer-rating": "Restaurant customer rating means AVG(CustomerReviews.customer_score) across its individual non-NULL review scores, using the inspected restaurant_id relationship. City or location averages weight individual reviews equally.",
    "restaurant-locations": "Restaurant locations identifies individual Restaurants rows, labelled by Restaurants.location. Locations are unique declared addresses; a restaurant is identified by restaurant_id. Restaurant names and cities come from Restaurants.",
    "sales-revenue": "Restaurant sales or revenue means SUM(RestaurantSales.net_amount) per restaurant. Dates use RestaurantSales.sold_at. NULL amounts remain NULL when no non-NULL values exist. Restaurants without sales have missing totals, not zero.",
    "reviews": "Restaurant review count is COUNT of CustomerReviews rows per restaurant, including rows with a NULL score. Restaurant counts count distinct Restaurants.restaurant_id, never reviews or transactions.",
    "comparison-grain": "Above-average ratings and below-average sales across restaurants compare each restaurant's metric to the average of per-restaurant metrics, excluding NULL metrics. Calendar months use the given local time context.",
    "declining-ratings": "Declining customer ratings over time means the latest recorded calendar-month average customer score is lower than the immediately previous recorded calendar-month average for that restaurant. Missing months do not establish a decline."
}

CASES = [
 (1, "Show me the first 10 records from the restaurant sales data.", "SELECT * FROM RestaurantSales ORDER BY sale_id LIMIT 10"),
 (2, "How many total records are in the database?", None),
 (3, "Show all available restaurant locations.", "SELECT DISTINCT location FROM Restaurants"),
 (4, "What is the average customer rating?", "SELECT AVG(customer_score) FROM CustomerReviews"),
 (5, "Show the total number of restaurants in each city.", "SELECT city,COUNT(*) FROM Restaurants GROUP BY city"),
 (6, "Give me the top 10 restaurant locations based on customer rating.", "SELECT r.location,AVG(v.customer_score) FROM Restaurants r JOIN CustomerReviews v USING(restaurant_id) GROUP BY r.restaurant_id ORDER BY AVG(v.customer_score) DESC LIMIT 10"),
 (7, "Show the 10 highest-rated restaurants.", "SELECT r.restaurant_name,AVG(v.customer_score) FROM Restaurants r JOIN CustomerReviews v USING(restaurant_id) GROUP BY r.restaurant_id ORDER BY AVG(v.customer_score) DESC LIMIT 10"),
 (8, "Which city has the highest average restaurant rating?", "SELECT r.city,AVG(v.customer_score) FROM Restaurants r JOIN CustomerReviews v USING(restaurant_id) GROUP BY r.city ORDER BY AVG(v.customer_score) DESC LIMIT 1"),
 (9, "Show the top 5 restaurants by total sales.", "SELECT r.restaurant_name,SUM(s.net_amount) FROM Restaurants r JOIN RestaurantSales s USING(restaurant_id) GROUP BY r.restaurant_id ORDER BY SUM(s.net_amount) DESC LIMIT 5"),
 (10, "Which restaurant has the most customer reviews?", "SELECT r.restaurant_name,COUNT(*) FROM Restaurants r JOIN CustomerReviews v USING(restaurant_id) GROUP BY r.restaurant_id ORDER BY COUNT(*) DESC,r.restaurant_name LIMIT 1"),
 (11, "Show restaurants with customer ratings above 4.", "SELECT r.restaurant_name,AVG(v.customer_score) FROM Restaurants r JOIN CustomerReviews v USING(restaurant_id) GROUP BY r.restaurant_id HAVING AVG(v.customer_score)>4"),
 (12, "Find restaurants in Cedar with ratings above 4.5.", "SELECT r.restaurant_name,AVG(v.customer_score) FROM Restaurants r JOIN CustomerReviews v USING(restaurant_id) WHERE r.city='Cedar' GROUP BY r.restaurant_id HAVING AVG(v.customer_score)>4.5"),
 (13, "Show restaurants with more than 100 customer reviews.", "SELECT r.restaurant_name,COUNT(*) FROM Restaurants r JOIN CustomerReviews v USING(restaurant_id) GROUP BY r.restaurant_id HAVING COUNT(*)>100"),
 (14, "Find restaurants whose total sales exceed the overall average restaurant total sales.", "WITH t AS(SELECT restaurant_id,SUM(net_amount) x FROM RestaurantSales GROUP BY restaurant_id) SELECT r.restaurant_name,t.x FROM t JOIN Restaurants r USING(restaurant_id) WHERE t.x>(SELECT AVG(x) FROM t)"),
 (15, "Calculate total sales for each restaurant.", "SELECT r.restaurant_name,SUM(s.net_amount) FROM Restaurants r LEFT JOIN RestaurantSales s USING(restaurant_id) GROUP BY r.restaurant_id"),
 (16, "Show average customer rating by city.", "SELECT r.city,AVG(v.customer_score) FROM Restaurants r JOIN CustomerReviews v USING(restaurant_id) GROUP BY r.city"),
 (17, "Count restaurants by location.", "SELECT location,COUNT(*) FROM Restaurants GROUP BY location"),
 (18, "Show monthly restaurant sales totals.", "SELECT strftime('%Y-%m',sold_at),SUM(net_amount) FROM RestaurantSales GROUP BY strftime('%Y-%m',sold_at)"),
 (19, "Compare average ratings across locations.", "SELECT r.location,AVG(v.customer_score) FROM Restaurants r JOIN CustomerReviews v USING(restaurant_id) GROUP BY r.location"),
 (20, "Show restaurant names, locations, customer ratings, and total sales.", "WITH v AS(SELECT restaurant_id,AVG(customer_score) rating FROM CustomerReviews GROUP BY restaurant_id),s AS(SELECT restaurant_id,SUM(net_amount) revenue FROM RestaurantSales GROUP BY restaurant_id) SELECT r.restaurant_name,r.location,v.rating,s.revenue FROM Restaurants r LEFT JOIN v USING(restaurant_id) LEFT JOIN s USING(restaurant_id)"),
 (21, "Find the top 10 restaurants based on customer ratings and total revenue.", None),
 (22, "Compare restaurant sales with their customer ratings.", "WITH v AS(SELECT restaurant_id,AVG(customer_score) rating FROM CustomerReviews GROUP BY restaurant_id),s AS(SELECT restaurant_id,SUM(net_amount) revenue FROM RestaurantSales GROUP BY restaurant_id) SELECT r.restaurant_name,s.revenue,v.rating FROM Restaurants r LEFT JOIN v USING(restaurant_id) LEFT JOIN s USING(restaurant_id)"),
 (23, "Find restaurants that have customer reviews but no recorded sales.", "SELECT r.restaurant_name FROM Restaurants r WHERE EXISTS(SELECT 1 FROM CustomerReviews v WHERE v.restaurant_id=r.restaurant_id) AND NOT EXISTS(SELECT 1 FROM RestaurantSales s WHERE s.restaurant_id=r.restaurant_id)"),
 (24, "Show the highest-rated restaurant in each city.", "WITH a AS(SELECT r.city,r.restaurant_name,AVG(v.customer_score) score FROM Restaurants r JOIN CustomerReviews v USING(restaurant_id) GROUP BY r.restaurant_id),b AS(SELECT *,ROW_NUMBER() OVER(PARTITION BY city ORDER BY score DESC,restaurant_name) n FROM a) SELECT city,restaurant_name,score FROM b WHERE n=1"),
 (25, "Identify restaurants whose sales increased compared with the previous month.", "WITH a AS(SELECT restaurant_id,strftime('%Y-%m',sold_at) m,SUM(net_amount) revenue FROM RestaurantSales GROUP BY restaurant_id,m),b AS(SELECT *,LAG(revenue) OVER(PARTITION BY restaurant_id ORDER BY m) previous FROM a) SELECT r.restaurant_name,b.m,b.revenue,b.previous FROM b JOIN Restaurants r USING(restaurant_id) WHERE revenue>previous"),
 (26, "Which restaurant locations have above-average ratings but below-average sales?", "WITH v AS(SELECT restaurant_id,AVG(customer_score) rating FROM CustomerReviews GROUP BY restaurant_id),s AS(SELECT restaurant_id,SUM(net_amount) revenue FROM RestaurantSales GROUP BY restaurant_id) SELECT r.location,v.rating,s.revenue FROM Restaurants r JOIN v USING(restaurant_id) JOIN s USING(restaurant_id) WHERE v.rating>(SELECT AVG(rating) FROM v) AND s.revenue<(SELECT AVG(revenue) FROM s)"),
 (27, "Find the top 10 restaurants by revenue within each city.", "WITH a AS(SELECT r.city,r.restaurant_name,SUM(s.net_amount) revenue FROM Restaurants r JOIN RestaurantSales s USING(restaurant_id) GROUP BY r.restaurant_id),b AS(SELECT *,ROW_NUMBER() OVER(PARTITION BY city ORDER BY revenue DESC,restaurant_name) n FROM a) SELECT city,restaurant_name,revenue FROM b WHERE n<=10 ORDER BY city,revenue DESC"),
 (28, "Compare this month's restaurant revenue with the previous month's revenue.", "SELECT strftime('%Y-%m',sold_at),SUM(net_amount) FROM RestaurantSales WHERE strftime('%Y-%m',sold_at) IN(strftime('%Y-%m','now'),strftime('%Y-%m','now','start of month','-1 month')) GROUP BY strftime('%Y-%m',sold_at)"),
 (29, "Identify restaurants with declining customer ratings over time.", "WITH a AS(SELECT restaurant_id,strftime('%Y-%m',recorded_at) m,AVG(customer_score) score FROM CustomerReviews GROUP BY restaurant_id,m),b AS(SELECT *,LAG(score) OVER(PARTITION BY restaurant_id ORDER BY m) previous,ROW_NUMBER() OVER(PARTITION BY restaurant_id ORDER BY m DESC) n FROM a) SELECT r.restaurant_name,b.score,b.previous FROM b JOIN Restaurants r USING(restaurant_id) WHERE n=1 AND score<previous"),
 (30, "Rank restaurant locations using average customer rating and total review count.", None),
 (40, "Show all records from RestaurantSales.", "SELECT * FROM RestaurantSales"),
]


def values(rows, ordered=False):
    def normalize(value):
        if isinstance(value, (int, float)):
            return ("number", round(float(value), 6))
        if value is None:
            return ("null", "")
        return ("text", str(value))
    normalized = [tuple(sorted(normalize(v) for v in (r.values() if isinstance(r, dict) else r))) for r in rows]
    return normalized if ordered else sorted(normalized)


def ranking_answer_matches(number, actual, database):
    """Independent identity/ranking oracle; displaying the score is optional.

    The question asks for entities (or a city/address), not a mandatory score
    column. Keys and names are both valid identifiers. No extra metric, wrong
    score, wrong ordering or wrong number of entities is accepted.
    """
    if number not in {6, 7, 8, 9, 10}:
        return None
    if number == 6:
        rows = database.execute("SELECT r.location,AVG(v.customer_score) FROM Restaurants r JOIN CustomerReviews v USING(restaurant_id) GROUP BY r.restaurant_id ORDER BY AVG(v.customer_score) DESC LIMIT 10").fetchall()
        variants = [rows, [(r[0],) for r in rows]]
    elif number == 8:
        rows = database.execute("SELECT r.city,AVG(v.customer_score) FROM Restaurants r JOIN CustomerReviews v USING(restaurant_id) GROUP BY r.city ORDER BY AVG(v.customer_score) DESC LIMIT 1").fetchall()
        variants = [rows, [(r[0],) for r in rows]]
    else:
        metric, table, limit = {7: ("AVG(f.customer_score)", "CustomerReviews", 10), 9: ("SUM(f.net_amount)", "RestaurantSales", 5), 10: ("COUNT(*)", "CustomerReviews", 1)}[number]
        query = f"SELECT r.restaurant_id,r.restaurant_name,{metric} AS metric FROM Restaurants r JOIN {table} f USING(restaurant_id) GROUP BY r.restaurant_id ORDER BY metric DESC,r.restaurant_name"
        rows = database.execute(query).fetchall()
        if number == 10:
            # No tie-breaker was requested: any actual maximum is valid.
            winners = [r for r in rows if r[2] == rows[0][2]] if rows else []
            variants = [[tuple(r[i] for i in indexes)] for r in winners
                        for indexes in ((0,), (1,), (0, 1), (0, 2), (1, 2), (0, 1, 2))]
        else:
            rows = rows[:limit]
            variants = [[tuple(r[i] for i in indexes) for r in rows]
                        for indexes in ((0,), (1,), (0, 1), (0, 2), (1, 2), (0, 1, 2))]
    return any(values(actual, True) == values(candidate, True) for candidate in variants)


def monthly_answer_matches(actual, expected):
    """Month labels and exact calendar starts are equivalent; raw dates aren't."""
    normalized = []
    for row in actual:
        fields = list(row.values()) if isinstance(row, dict) else list(row)
        for index, field in enumerate(fields):
            if not isinstance(field, str) or len(field) <= 7:
                continue
            try:
                stamp = datetime.fromisoformat(field)
            except ValueError:
                continue
            if stamp.day == 1 and (stamp.hour, stamp.minute, stamp.second, stamp.microsecond) == (0, 0, 0, 0):
                fields[index] = stamp.strftime("%Y-%m")
        normalized.append(fields)
    return values(normalized) == values(expected)


def period_comparison_answer_matches(actual, expected, *, today=None):
    """Accept period rows or labelled comparison columns, checking each total.

    A wide result must identify current and previous values unambiguously;
    sorting two numbers cannot establish their association with the periods.
    """
    if monthly_answer_matches(actual, expected):
        return True
    if len(actual) != 1 or not isinstance(actual[0], dict) or len(actual[0]) != 2:
        return False
    from agent.reasoning.deterministic_planner import words
    current = (today or date.today()).replace(day=1)
    previous = (current - timedelta(days=1)).strftime("%Y-%m")
    current = current.strftime("%Y-%m")
    reference = dict(expected)
    if set(reference) != {current, previous}:
        return False
    labelled = {}
    for name, value in actual[0].items():
        tokens = set(words(name))
        present, prior = bool(tokens & {"this", "current"}), bool(tokens & {"last", "previous", "prior"})
        if present == prior:
            return False
        period = current if present else previous
        if period in labelled:
            return False
        labelled[period] = value
    return all(values([[labelled[period]]]) == values([[reference[period]]]) for period in (current, previous))


def entity_answer_matches(number, actual, database):
    """Compare independently selected entities, permitting IDs or names.

    Threshold questions need not display the tested metric; an explicit metric
    report must. Any displayed metric must equal the independent calculation.
    """
    if number == 29:
        return recorded_change_answer_matches(actual, database)
    if number == 26:
        return relative_mean_answer_matches(actual, database)
    if number == 25:
        return calendar_change_answer_matches(actual, database)
    if number not in {11, 12, 13, 14, 15, 22, 23}:
        return None
    oracle = next(query for case, _, query in CASES if case == number)
    identities = dict(database.execute("SELECT restaurant_name,restaurant_id FROM Restaurants"))
    cursor = database.execute(oracle)
    metrics = tuple(range(2, len(cursor.description) + 1))
    expected = [(identities[name], name, *values) for name, *values in cursor]
    selections = [(0, *metrics), (1, *metrics), (0, 1, *metrics)]
    if number in {11, 12, 13, 14}:
        selections += [(0,), (1,), (0, 1)]
    return any(values(actual) == values([tuple(row[i] for i in selection) for row in expected]) for selection in selections)


def calendar_change_answer_matches(actual, database, *, today=None):
    """Verify identified entities and optional metrics for disclosed current scope.

    The original historical LAG query remains in CASES for diagnostics. The
    ordinary current-versus-previous question does not require displaying every
    historical month pair or returning the historical calculation's columns.
    """
    from agent.reasoning.deterministic_planner import words
    today = today or date.today()
    current = today.strftime("%Y-%m")
    previous = (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    owners = {row[0]: dict(zip(("restaurant_name", "city", "location"), row[1:]))
              for row in database.execute("SELECT restaurant_id,restaurant_name,city,location FROM Restaurants")}
    names = {row["restaurant_name"]: key for key, row in owners.items()}
    expected = {identifier: (now, prior) for identifier, now, prior in database.execute("""
        WITH a AS(SELECT restaurant_id,strftime('%Y-%m',sold_at) m,SUM(net_amount) revenue
            FROM RestaurantSales GROUP BY restaurant_id,m)
        SELECT c.restaurant_id,c.revenue,p.revenue FROM a c JOIN a p USING(restaurant_id)
        WHERE c.m=? AND p.m=? AND c.revenue>p.revenue""", (current, previous))}
    seen = set()
    for row in actual:
        if not isinstance(row, dict): return False
        identifiers, consumed = set(), set()
        for name, value in row.items():
            if isinstance(value, str) and value in names:
                identifiers.add(names[value]); consumed.add(name)
            elif type(value) is int and value in owners and set(words(name)) & {"id", "identifier", "key"}:
                identifiers.add(value); consumed.add(name)
        if len(identifiers) != 1: return False
        identifier = next(iter(identifiers))
        if identifier not in expected or identifier in seen: return False
        seen.add(identifier)
        metrics = set()
        for name, value in row.items():
            if name in consumed: continue
            if name in owners[identifier]:
                if value != owners[identifier][name]: return False
                continue
            tokens = set(words(name))
            if tokens & {"month", "period", "date"}:
                if not isinstance(value, str) or value[:7] != current: return False
                continue
            prior = bool(tokens & {"previous", "prior", "last"})
            if (prior and tokens & {"current", "this", "latest"} or type(value) not in {int, float}
                    or not tokens & {"sales", "revenue", "amount", "total"}): return False
            role = 1 if prior else 0
            if role in metrics or values([[value]]) != values([[expected[identifier][role]]]): return False
            metrics.add(role)
    return seen == set(expected) and len(actual) == len(expected)


def relative_mean_answer_matches(actual, database):
    """A selection asks for locations; independently check any extra values."""
    from agent.reasoning.deterministic_planner import words
    owners = {row[0]: dict(zip(("restaurant_name", "city", "location"), row[1:]))
              for row in database.execute("SELECT restaurant_id,restaurant_name,city,location FROM Restaurants")}
    locations = {data["location"]: key for key, data in owners.items()}
    oracle = next(query for case, _, query in CASES if case == 26)
    expected = {locations[location]: (rating, revenue) for location, rating, revenue in database.execute(oracle)}
    seen = set()
    for row in actual:
        if not isinstance(row, dict): return False
        identifiers = {locations[value] for value in row.values() if isinstance(value, str) and value in locations}
        if len(identifiers) != 1: return False  # The requested address is mandatory.
        identifier = next(iter(identifiers))
        if identifier not in expected or identifier in seen: return False
        seen.add(identifier)
        metrics = set()
        for name, value in row.items():
            if name in owners[identifier]:
                if value != owners[identifier][name]: return False
            elif type(value) is int and set(words(name)) & {"id", "identifier", "key"}:
                if value != identifier: return False
            else:
                tokens = set(words(name))
                rating = bool(tokens & {"rating", "ratings", "score"})
                revenue = bool(tokens & {"sales", "revenue", "amount"})
                if rating == revenue or type(value) not in {int, float}: return False
                role = 0 if rating else 1
                if role in metrics or values([[value]]) != values([[expected[identifier][role]]]): return False
                metrics.add(role)
    return seen == set(expected) and len(actual) == len(expected)


def recorded_change_answer_matches(actual, database):
    """Check identified entities and every displayed temporal value independently."""
    from agent.reasoning.deterministic_planner import words
    owners = {row[0]: dict(zip(("restaurant_name", "city", "location"), row[1:]))
              for row in database.execute("SELECT restaurant_id,restaurant_name,city,location FROM Restaurants")}
    names = {fields["restaurant_name"]: key for key, fields in owners.items()}
    oracle = next(query for case, _, query in CASES if case == 29)
    expected = {names[name]: (current, previous) for name, current, previous in database.execute(oracle)}
    seen = set()
    for row in actual:
        if not isinstance(row, dict): return False
        identifiers, consumed = set(), set()
        for name, value in row.items():
            if isinstance(value, str) and value in names:
                identifiers.add(names[value]); consumed.add(name)
            elif type(value) is int and value in owners and set(words(name)) & {"id", "identifier", "key"}:
                identifiers.add(value); consumed.add(name)
        if len(identifiers) != 1: return False
        identifier = next(iter(identifiers))
        if identifier not in expected or identifier in seen: return False
        seen.add(identifier)
        metrics = set()
        for name, value in row.items():
            if name in consumed: continue
            if name in owners[identifier]:
                if value != owners[identifier][name]: return False
                continue
            tokens = set(words(name))
            previous = bool(tokens & {"previous", "prior", "last"})
            current = bool(tokens & {"current", "this", "latest"})
            if previous and current or type(value) not in {int, float}: return False
            role = 1 if previous else 0
            if role in metrics or values([[value]]) != values([[expected[identifier][role]]]): return False
            metrics.add(role)
    return seen == set(expected) and len(actual) == len(expected)


def enriched_answer_matches(number, actual, database):
    """Require every requested value and independently check extra context."""
    if number != 20:
        return None
    expected = database.execute("""WITH v AS(SELECT restaurant_id,AVG(customer_score) rating FROM CustomerReviews GROUP BY restaurant_id),
        s AS(SELECT restaurant_id,SUM(net_amount) revenue FROM RestaurantSales GROUP BY restaurant_id)
        SELECT r.restaurant_name,r.location,v.rating,s.revenue,r.restaurant_id,r.city
        FROM Restaurants r LEFT JOIN v USING(restaurant_id) LEFT JOIN s USING(restaurant_id)""").fetchall()
    # Names, addresses and BOTH metrics remain mandatory. No returned field is
    # ignored: additional identity/city values must equal the reference too.
    variants = [(0, 1, 2, 3), (0, 1, 2, 3, 4), (0, 1, 2, 3, 5), (0, 1, 2, 3, 4, 5)]
    return any(values(actual) == values([tuple(row[i] for i in variant) for row in expected]) for variant in variants)


def authenticate(client, backend="sqlite"):
    credentials = {"email": "live-validation@example.test" if backend == "sqlite" else f"{backend}-live-validation@example.test", "password": "DisposableValidation42!"}
    login = client.post("/api/auth/login", json=credentials)
    if login.status_code != 200:
        response = client.post("/api/auth/signup", json={**credentials, "name": "Live Validation"})
        response.raise_for_status()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", default="1,2,6")
    parser.add_argument("--backend", choices=["mssql"], default="mssql")
    parser.add_argument("--base", default=BASE)
    parser.add_argument("--stop-on-failure", action="store_true")
    args = parser.parse_args()
    identifiers = applicable_cases(int(i) for i in args.cases.split(","))
    if not identifiers:
        return
    path = prepare()
    report = DIRECTORY / f"live-{args.backend}-questions.json"
    records = json.loads(report.read_text()) if report.exists() else []
    with httpx.Client(base_url=args.base, timeout=httpx.Timeout(1800, connect=10)) as client:
        authenticate(client, args.backend)
        # Disconnect only this dedicated validation user's test connections.
        existing = client.get("/api/databases").json()
        label = "Disposable " + args.backend
        for item in existing:
            if item["connected"] and item["label"] != label:
                client.post(f"/api/databases/{item['id']}/disconnect").raise_for_status()
        entry = next((e for e in existing if e["label"] == label), None)
        if not entry:
            payload = {"dialect": "sqlite", "label": label, "host": "", "port": 0, "username": "", "password": "", "database": str(path)}
            if args.backend == "mssql":
                fixture = json.loads((DIRECTORY / "mssql-fixture.json").read_text())
                payload.update(dialect="mssql", **fixture)
            if args.backend == "mysql":
                from config import DB_PATH
                from email_service.crypto import decrypt
                production = sqlite3.connect(Path(DB_PATH).resolve().as_uri() + "?mode=ro", uri=True)
                production.row_factory = sqlite3.Row
                row = production.execute("SELECT * FROM database_connections WHERE dialect='mysql' LIMIT 1").fetchone()
                production.close()
                if not row:
                    raise RuntimeError("No configured MySQL connection is available")
                import mysql.connector
                connection = mysql.connector.connect(host=row["host"], port=row["port"], user=row["username"], password=decrypt(row["password_enc"]))
                name = "atlas_validation_" + uuid4().hex[:12]
                cursor = connection.cursor()
                cursor.execute(f"CREATE DATABASE `{name}`")
                cursor.execute(f"USE `{name}`")
                cursor.execute("CREATE TABLE Restaurants (restaurant_id INT PRIMARY KEY, restaurant_name VARCHAR(64) NOT NULL, city VARCHAR(64) NOT NULL, location VARCHAR(64) NOT NULL UNIQUE)")
                cursor.execute("CREATE TABLE RestaurantSales (sale_id INT PRIMARY KEY, restaurant_id INT NOT NULL, sold_at DATE NOT NULL, net_amount DOUBLE, FOREIGN KEY(restaurant_id) REFERENCES Restaurants(restaurant_id))")
                cursor.execute("CREATE TABLE CustomerReviews (review_id INT PRIMARY KEY, restaurant_id INT NOT NULL, recorded_at DATE NOT NULL, customer_score DOUBLE, FOREIGN KEY(restaurant_id) REFERENCES Restaurants(restaurant_id))")
                with sqlite3.connect(path) as source:
                    for table in ("Restaurants", "RestaurantSales", "CustomerReviews"):
                        data = source.execute(f'SELECT * FROM "{table}"').fetchall()
                        binds = ",".join(["%s"] * len(data[0]))
                        cursor.executemany(f"INSERT INTO `{table}` VALUES ({binds})", data)
                connection.commit(); cursor.close(); connection.close()
                payload.update(dialect="mysql", host=row["host"], port=row["port"], username=row["username"], password=decrypt(row["password_enc"]), database=name)
            response = client.post("/api/databases", json=payload); response.raise_for_status()
            entry = response.json()
            assert entry["connected"], entry.get("warning")
        elif not entry.get("connected"):
            client.post(f"/api/databases/{entry['id']}/connect").raise_for_status()
        current = client.get("/api/analytical-metadata").json()
        if current.get("metadata", {}).get("definitions") != DEFINITIONS:
            client.put("/api/analytical-metadata", json={"definitions": DEFINITIONS}).raise_for_status()
        for number, question, oracle in CASES:
            if number not in identifiers:
                continue
            started, terminal = time.perf_counter(), None
            print(f"START {args.backend} case={number}: {question}", flush=True)
            with client.stream("POST", "/api/chat/ask", json={"question": question}) as response:
                response.raise_for_status()
                kind = ""
                for line in response.iter_lines():
                    if line.startswith("event:"):
                        kind = line[6:].strip()
                    elif line.startswith("data:"):
                        payload = json.loads(line[5:])
                        if kind in {"answer", "error", "cancelled"}:
                            terminal = {"kind": kind, **payload}
            result = (terminal or {}).get("result") or {}
            rows = result.get("rows", [])
            all_rows = list(rows)
            pagination = result.get("pagination") or {}
            for page in range(2, pagination.get("total_pages", 1) + 1):
                all_rows.extend(client.get(f"/api/results/{result['result_id']}", params={"page": page, "page_size": pagination["page_size"]}).json()["rows"])
            with sqlite3.connect(path) as db:
                expected = db.execute(oracle).fetchall() if oracle else None
                ranking_correct = ranking_answer_matches(number, all_rows, db)
                entity_correct = entity_answer_matches(number, all_rows, db)
                enriched_correct = enriched_answer_matches(number, all_rows, db)
            correct = bool(result.get("clarification")) if oracle is None else values(all_rows, number in {1, 6, 7, 8, 9}) == values(expected, number in {1, 6, 7, 8, 9})
            if ranking_correct is not None:
                correct = ranking_correct
            if entity_correct is not None:
                correct = entity_correct
            if enriched_correct is not None:
                correct = enriched_correct
            if number == 18:
                correct = monthly_answer_matches(all_rows, expected)
            if number == 28:
                correct = period_comparison_answer_matches(all_rows, expected)
            if oracle and not result.get("verification", {}).get("status") == "VERIFIED":
                correct = False
            audit = {}
            if terminal and terminal.get("chat_id"):
                appdb = DIRECTORY / "application.db"
                with sqlite3.connect(appdb) as db:
                    raw = db.execute("SELECT plan_json,result_json FROM messages WHERE chat_id=? AND role='assistant' ORDER BY id DESC LIMIT 1", (terminal["chat_id"],)).fetchone()
                    if raw:
                        audit = {"plan": json.loads(raw[0]) if raw[0] else None, "private_result": json.loads(raw[1]) if raw[1] else None}
            record = {"case": number, "question": question, "backend": args.backend,
                      "elapsed_seconds": time.perf_counter() - started, "correct": correct,
                      "expected": expected, "rows": all_rows, "terminal": terminal, "audit": audit}
            records = [r for r in records if r["case"] != number] + [record]
            report.write_text(json.dumps(records, indent=2, default=str), encoding="utf-8")
            print(json.dumps({k: record[k] for k in ("case", "elapsed_seconds", "correct")} | {
                "verification": result.get("verification", {}).get("status"),
                "error": (result.get("error") or {}).get("code")}), flush=True)
            if args.stop_on_failure and not correct:
                raise SystemExit(1)


if __name__ == "__main__":
    main()
