from .helpers import parse_text_file

SQL = '''-- schema
CREATE TABLE users (
    id SERIAL PRIMARY KEY,
    email VARCHAR(255) NOT NULL UNIQUE,
    created_at TIMESTAMP DEFAULT now()
);

CREATE TABLE orders (
    id INT,
    user_id INT NOT NULL REFERENCES users(id),
    total NUMERIC(10, 2),
    note TEXT DEFAULT 'a;b',
    PRIMARY KEY (id),
    CONSTRAINT fk_t FOREIGN KEY (id) REFERENCES items (item_id)
);

CREATE INDEX idx_orders_user ON orders (user_id);
ALTER TABLE orders ADD CONSTRAINT fk2 FOREIGN KEY (user_id) REFERENCES users (id);
INSERT INTO users (email) VALUES ('x@y.z');
CREATE FUNCTION f() RETURNS int AS $$ BEGIN RETURN 1; END; $$ LANGUAGE plpgsql;
'''


def test_sql(tmp_path):
    pf = parse_text_file(tmp_path, "db/schema.sql", SQL)
    syms = {s.name: s for s in pf.symbols}
    assert {"users", "orders", "idx_orders_user", "f"} <= set(syms)
    users = syms["users"]
    assert (users.start_line, users.end_line) == (2, 6)
    assert [c["name"] for c in users.meta["columns"]] == ["id", "email", "created_at"]
    assert users.meta["columns"][1]["type"] == "VARCHAR(255)" and users.meta["primary_key"] == ["id"]
    orders = syms["orders"]
    assert [c["name"] for c in orders.meta["columns"]] == ["id", "user_id", "total", "note"]
    assert orders.meta["primary_key"] == ["id"]
    fks = {(r.meta["from_table"], r.target, tuple(r.meta["columns"])) for r in pf.refs if r.kind == "foreign_key"}
    assert fks == {("orders", "users", ("user_id",)), ("orders", "items", ("id",))}  | \
        {("orders", "users", ("user_id",))}
    assert any(r.kind == "index_on" and r.target == "orders" for r in pf.refs)
    assert syms["f"].kind == "function"
    assert any(c.kind == "sql_script" and "INSERT" in c.text for c in pf.chunks)


OPENAPI = '''openapi: 3.0.0
info:
  title: Shop
  version: "1.0"
paths:
  /items:
    get:
      summary: List items
      operationId: listItems
      tags: [items]
      parameters:
        - name: limit
          in: query
          schema:
            type: integer
      responses:
        "200":
          description: ok
          content:
            application/json:
              schema:
                type: array
                items:
                  $ref: "#/components/schemas/Item"
    post:
      summary: Create item
      operationId: createItem
      requestBody:
        content:
          application/json:
            schema:
              $ref: "#/components/schemas/Item"
      responses:
        "201":
          description: created
components:
  schemas:
    Item:
      type: object
      required: [name]
      properties:
        name:
          type: string
        price:
          type: number
'''


def test_openapi_yaml(tmp_path):
    pf = parse_text_file(tmp_path, "openapi.yaml", OPENAPI)
    assert pf.parser == "openapi" and pf.error is None
    syms = {s.name: s for s in pf.symbols}
    assert set(syms) == {"GET /items", "POST /items", "Item"}
    assert (syms["GET /items"].start_line, syms["GET /items"].end_line) == (7, 24)
    assert (syms["POST /items"].start_line, syms["POST /items"].end_line) == (25, 35)
    assert syms["GET /items"].meta["operationId"] == "listItems"
    ep = next(c for c in pf.chunks if c.title == "GET /items")
    assert "limit (query, integer)" in ep.text and "200: ok -> array<Item>" in ep.text
    sch = next(c for c in pf.chunks if c.kind == "api_schema")
    assert "name (string, required)" in sch.text and sch.start_line == 38
    assert {(r.meta["from"], r.target) for r in pf.refs} == {("GET /items", "Item"), ("POST /items", "Item")}


def test_openapi_json_and_bad_spec(tmp_path):
    pf = parse_text_file(tmp_path, "swagger.json", '{\n "swagger": "2.0",\n "info": {"title": "x"},\n "paths": {\n  "/a": {\n   "get": {\n    "summary": "S"\n   }\n  }\n }\n}\n')
    assert [s.name for s in pf.symbols] == ["GET /a"] and pf.symbols[0].start_line == 6
    bad = parse_text_file(tmp_path, "openapi.yml", "openapi: [unclosed\n")
    assert bad.error and bad.chunks


LOG = '''2024-05-01 10:00:00,100 INFO  app.start Starting server
2024-05-01 10:00:01,200 DEBUG app.db connected
2024-05-01 10:00:05,300 ERROR app.orders Failed to create order 42
Traceback (most recent call last):
  File "/srv/app/orders/service.py", line 17, in create_order
    return repo.save(order)
  File "/srv/app/orders/repo.py", line 8, in save
    raise ValueError("bad total")
ValueError: bad total
2024-05-01 10:00:06,000 WARN  app.cache slow response 1200ms
2024-05-01 10:00:07,000 ERROR app.api java side
java.lang.NullPointerException: x is null
\tat com.shop.OrderService.place(OrderService.java:88)
\tat com.shop.Api.handle(Api.java:12)
2024-05-01 10:00:08,000 INFO  app.api done
'''


def test_logs(tmp_path):
    pf = parse_text_file(tmp_path, "logs/app.log", LOG.replace("\\t", "\t"))
    errs = [c for c in pf.chunks if c.kind == "log_error"]
    assert [(c.start_line, c.end_line) for c in errs] == [(3, 9), (10, 10), (11, 14)]
    assert errs[0].meta["exception"] == "ValueError" and errs[0].meta["level"] == "ERROR"
    assert errs[2].meta["exception"] == "java.lang.NullPointerException"
    frames = [(r.target, r.meta["line_no"], r.meta["function"]) for r in pf.refs if r.kind == "stack_frame"]
    assert ("/srv/app/orders/service.py", 17, "create_order") in frames
    assert ("OrderService.java", 88, "com.shop.OrderService.place") in frames
    summ = next(c for c in pf.chunks if c.kind == "log_summary")
    assert "ERROR=2" in summ.text and "WARN=1" in summ.text and "2024-05-01 10:00:00" in summ.text
    assert any(c.kind == "log_window" and c.start_line == 1 for c in pf.chunks)


JUNIT = '''<?xml version="1.0"?>
<testsuites>
<testsuite name="tests.test_orders" tests="3" failures="1" errors="0" skipped="1">
  <testcase classname="tests.test_orders.TestOrders" name="test_ok" time="0.1"/>
  <testcase classname="tests.test_orders.TestOrders" name="test_total" time="0.2">
    <failure message="assert 3 == 4">Traceback (most recent call last):
  File "tests/test_orders.py", line 21, in test_total
    assert calc(1) == 4
AssertionError: assert 3 == 4</failure>
  </testcase>
  <testcase classname="tests.test_orders.TestOrders" name="test_skip"><skipped/></testcase>
</testsuite>
</testsuites>
'''


def test_junit(tmp_path):
    pf = parse_text_file(tmp_path, "reports/junit.xml", JUNIT)
    summ = next(c for c in pf.chunks if c.kind == "test_summary")
    assert "3 tests, 1 failures" in summ.text and summ.meta["skipped"] == 1
    fail = next(c for c in pf.chunks if c.kind == "test_failure")
    assert fail.title == "tests.test_orders.TestOrders.test_total" and fail.start_line == 5
    assert "assert 3 == 4" in fail.text
    assert ("tests/test_orders.py", 21) in {(r.target, r.meta["line_no"]) for r in pf.refs if r.kind == "stack_frame"}
    assert pf.refs[0].kind == "test_ref"


def test_junit_xxe_and_html_report(tmp_path):
    evil = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a SYSTEM "file:///etc/passwd">]><testsuite name="&a;"><testcase name="t"/></testsuite>'
    pf = parse_text_file(tmp_path, "reports/junit-evil.xml", evil)
    assert pf.error and "root:" not in "".join(c.text for c in pf.chunks)
    html = parse_text_file(tmp_path, "reports/test-report.html", "<html><script>var x=1</script><body><h1>Results</h1><p>5 passed</p></body></html>")
    assert "5 passed" in html.chunks[0].text and "var x" not in html.chunks[0].text
