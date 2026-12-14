"""Browser-only demo walkthrough (Playwright, dev tool): python scripts/demo_walkthrough.py http://127.0.0.1:8501 <shots dir>.
Needs playwright and Chrome; the dashboard must be running. Screenshots one per step."""
import re
import sys
import time

from playwright.sync_api import sync_playwright

BASE = sys.argv[1]
OUT = sys.argv[2]
NAME = "Demo Analyst"
n = 0


def idle(pg, extra=1.0):
    time.sleep(0.8)
    pg.wait_for_function(
        "!document.querySelector('[data-testid=\"stStatusWidget\"]') || "
        "!document.querySelector('[data-testid=\"stStatusWidget\"]').innerText.match(/Running|Connecting/)",
        timeout=120000)
    time.sleep(extra)


def shot(pg, label, height=1500):
    global n
    n += 1
    pg.set_viewport_size({"width": 1440, "height": height})
    time.sleep(0.8)
    path = f"{OUT}/{n:02d}_{label}.png"
    pg.screenshot(path=path)
    print("shot", path, flush=True)


def nav(pg, label):
    pg.locator('[data-testid="stSidebarNav"] a', has_text=label).first.click()
    idle(pg, 1.5)


def button(pg, name):
    b = pg.get_by_role("button", name=name).first
    b.wait_for(state="visible")
    assert b.is_enabled(), f"button {name!r} is disabled"
    b.click()
    idle(pg, 1.5)


def wait_text(pg, pattern, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        if re.search(pattern, pg.locator("body").inner_text()):
            return
        time.sleep(1)
    raise AssertionError(f"text {pattern!r} not shown")


def run_and_watch(pg):
    nav(pg, "Transformation Run")
    button(pg, "Run transformation")
    wait_text(pg, r"Run \S+ started")
    wait_text(pg, r"All done|Attention needed|A file failed")
    idle(pg, 2.5)


with sync_playwright() as p:
    b = p.chromium.launch(channel="chrome", headless=True)
    pg = b.new_page(viewport={"width": 1440, "height": 1500})
    pg.goto(f"{BASE}/Transformation_Demo_controls", wait_until="networkidle")
    idle(pg, 2)
    shot(pg, "real_workspace_no_demo_controls", 900)
    # 1. switch to the Demo workspace and give a name (sidebar)
    pg.locator('[data-testid="stSidebar"] [data-testid="stSelectbox"]').filter(has_text="Workspace").click()
    pg.get_by_role("option", name="Demo (synthetic)").click()
    idle(pg, 2)
    f = pg.get_by_label("Your name (recorded with every action)")
    f.fill(NAME)
    f.press("Enter")
    idle(pg, 1)
    shot(pg, "demo_workspace")
    # 2. generate the demo data
    nav(pg, "Transformation Demo controls")
    button(pg, "Generate / reset demo data")
    wait_text(pg, "demo written under")
    shot(pg, "demo_generated", 1000)
    # 3. ready files
    nav(pg, "Transformation Ready")
    wait_text(pg, "ready")
    shot(pg, "ready_two_files", 1100)
    # 4. run: draft layouts are dry-run only -> held, awaiting approval
    run_and_watch(pg)
    shot(pg, "run_held_awaiting_approval", 1100)
    # 5. approve both layouts after reviewing each pack
    for layout in ("demo_orders_report", "demo_order_export"):
        nav(pg, "Transformation Approve")
        sel = pg.locator('[data-testid="stSelectbox"]').filter(has_text="Layout awaiting approval")
        sel.click()
        pg.get_by_role("option", name=re.compile(layout)).click()
        idle(pg, 2)
        shot(pg, f"approve_review_{layout}", 3200)
        name = pg.get_by_label("Approver name")
        name.fill(NAME)
        name.press("Enter")
        idle(pg)
        pg.get_by_text("I have reviewed the sample output").click()
        idle(pg)
        button(pg, f"Approve {layout}")
        wait_text(pg, f"{layout} approved by {NAME}")
        shot(pg, f"approved_{layout}", 900)
    # 6. run again -> published; results and completed
    run_and_watch(pg)
    shot(pg, "run_published", 1100)
    nav(pg, "Transformation Results")
    shot(pg, "results", 2200)
    nav(pg, "Transformation Completed")
    shot(pg, "completed", 1100)
    # 7. a file with an unknown customer ID -> run -> failure with reason
    nav(pg, "Transformation Demo controls")
    button(pg, "Add a file with an unknown Customer ID")
    wait_text(pg, "demo written under")
    run_and_watch(pg)
    shot(pg, "run_one_failed", 1100)
    nav(pg, "Transformation Failures")
    shot(pg, "failures_unmapped", 2000)
    # 8. map the value (new table version), retry the affected file -> published
    nav(pg, "Transformation Mappings")
    shot(pg, "mappings_unmapped_value", 1400)
    v = pg.get_by_label(re.compile("Mapped value for 'C-011'"))
    v.fill("CUST-0011")
    v.press("Enter")
    idle(pg)
    by = pg.get_by_label("Your name", exact=True)
    by.fill(NAME)
    by.press("Enter")
    idle(pg)
    button(pg, "Save as demo_customer_ids v2")
    wait_text(pg, "Saved demo_customer_ids v2")
    shot(pg, "mapping_saved_v2", 1400)
    button(pg, re.compile(r"Retry affected files"))
    wait_text(pg, r"Run \S+ started")
    wait_text(pg, r"All done|Attention needed|A file failed")
    idle(pg, 2.5)
    shot(pg, "retry_published", 1100)
    # 9. a new valid file -> ready -> run
    nav(pg, "Transformation Demo controls")
    button(pg, "Add a new valid file")
    wait_text(pg, "added Demo Client 2 file")
    nav(pg, "Transformation Ready")
    idle(pg, 3)
    shot(pg, "ready_new_file", 1100)
    run_and_watch(pg)
    shot(pg, "run_new_file_published", 1100)
    # 10. audit
    nav(pg, "Transformation Audit")
    shot(pg, "audit", 1300)
    b.close()
