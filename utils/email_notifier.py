"""Automated Email Notifier for Playwright Regression Test Runs.

Sends comprehensive HTML email notifications with:
- Vibrant Green (Pass) and Red (Fail) status indicators
- Executive Scenario Checklist Matrix (Existing App vs New App)
- Interactive Step-by-Step Test Execution Checklist with status badges
- Embedded inline screenshot and attachment of the failed page area on failure
- Run statistics, duration, and GitHub Actions workflow links
"""

import os
import sys
import html as html_lib
import smtplib
import json
import xml.etree.ElementTree as ET
from pathlib import Path

# Ensure project root is in sys.path so 'utils.*' imports work from anywhere
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.image import MIMEImage
from email.mime.base import MIMEBase
from email import encoders
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))

try:
    from utils.video_helper import find_videos, trim_video_to_last_n_seconds, clean_passed_videos
except ImportError:
    from video_helper import find_videos, trim_video_to_last_n_seconds, clean_passed_videos


def get_git_info() -> dict:
    """Retrieve run metadata from environment or GitHub Actions."""
    repo = os.environ.get("GITHUB_REPOSITORY", "Saravanan0908/ChartApps-Team_Tracker_Reg")
    server_url = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    run_url = f"{server_url}/{repo}/actions/runs/{run_id}" if run_id else f"{server_url}/{repo}/actions"
    commit_sha = os.environ.get("GITHUB_SHA", "Local")[:7]
    branch = os.environ.get("GITHUB_REF_NAME", "main")
    event = os.environ.get("GITHUB_EVENT_NAME", "manual")
    return {
        "repo": repo,
        "run_url": run_url,
        "commit_sha": commit_sha,
        "branch": branch,
        "event": event,
    }


def parse_test_results() -> dict:
    """Parse junit XML and step execution json to extract test status, timing, and errors."""
    xml_path = Path("reports/junit_report.xml")
    json_path = Path("reports/step_execution.json")

    total_tests = 1
    failures_count = 0
    errors_count = 0
    time_taken = "0.0"
    failure_details = []
    testcases = []

    if xml_path.exists():
        try:
            tree = ET.parse(xml_path)
            root = tree.getroot()
            suite = root if root.tag == "testsuite" else root.find("testsuite")
            if suite is not None:
                total_tests = int(suite.attrib.get("tests", "1"))
                failures_count = int(suite.attrib.get("failures", "0"))
                errors_count = int(suite.attrib.get("errors", "0"))
                time_taken = suite.attrib.get("time", "0.0")

                for tc in suite.iter("testcase"):
                    tc_name = tc.attrib.get("name", "Unknown Test")
                    tc_time = tc.attrib.get("time", "0.0")
                    is_failed = False
                    err_msg = ""
                    for failure in tc.iter("failure"):
                        is_failed = True
                        err_msg = failure.attrib.get("message", "Assertion failed")
                        failure_details.append({
                            "message": f"[{tc_name}] {err_msg}",
                            "trace": (failure.text or "").strip()[-1200:],
                        })
                    for error in tc.iter("error"):
                        is_failed = True
                        err_msg = error.attrib.get("message", "Error")
                        failure_details.append({
                            "message": f"[{tc_name}] {err_msg}",
                            "trace": (error.text or "").strip()[-1200:],
                        })
                    testcases.append({
                        "name": tc_name,
                        "time": tc_time,
                        "passed": not is_failed,
                        "error": err_msg,
                    })
        except Exception as e:
            print(f"[WARNING] Could not parse junit XML: {e}")

    # Parse multi-scenario suites and step records
    step_records = []
    suites_data = []
    if json_path.exists():
        try:
            with open(json_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                suites_data = data.get("suites", [])
                step_records = data.get("steps", [])
                if not time_taken or time_taken == "0.0":
                    total_suite_elapsed = sum(float(s.get("elapsed", 0) or 0) for s in suites_data)
                    time_taken = f"{total_suite_elapsed:.2f}" if total_suite_elapsed > 0 else str(data.get("elapsed", "0.0"))
                if failures_count == 0 and data.get("failed_count", 0) > 0:
                    failures_count = data.get("failed_count")
        except Exception as e:
            print(f"[WARNING] Could not parse step json: {e}")

    # If no suites in json, create default single suite entry from step_records
    if not suites_data and step_records:
        suites_data = [{
            "suite": "Regression Test",
            "total_steps": len(step_records),
            "passed_count": len([s for s in step_records if s.get("status") == "PASSED"]),
            "failed_count": len([s for s in step_records if s.get("status") != "PASSED"]),
            "steps": step_records,
        }]

    # Fallback to CI job status if pytest crashed before generating reports
    if failures_count == 0 and errors_count == 0 and os.environ.get("JOB_STATUS", "").lower() == "failure":
        errors_count = 1
        failure_details.append({
            "message": "Workflow step failed before JUnit XML was generated",
            "trace": "Check GitHub Actions step logs for the exact failure trace.",
        })

    is_passed = (failures_count == 0 and errors_count == 0)
    return {
        "is_passed": is_passed,
        "total": total_tests,
        "failures": failures_count,
        "errors": errors_count,
        "duration": time_taken,
        "failure_details": failure_details,
        "testcases": testcases,
        "suites": suites_data,
        "steps": step_records,
    }


def find_screenshots() -> list[Path]:
    """Find all failure screenshot images in reports directory."""
    screenshots_dir = Path("reports/screenshots")
    if not screenshots_dir.exists():
        return []
    pngs = sorted(screenshots_dir.glob("*.png"), key=os.path.getmtime, reverse=True)
    return pngs


def build_email_html(results: dict, git_info: dict, screenshot_cid: str = "", video_filename: str = "") -> str:
    """Generate clean, modern HTML email report matching light-card PASS/FAIL dashboard layout."""
    esc = html_lib.escape
    is_passed = results["is_passed"]
    status_text = "PASSED" if is_passed else "FAILED"
    status_symbol = "&#10003;" if is_passed else "&#10005;"

    # Theme palette (clean emerald/blue on PASS, crisp rose/red on FAIL)
    accent_color = "#10b981" if is_passed else "#ef4444"
    accent_dark = "#059669" if is_passed else "#dc2626"
    hero_bg = "linear-gradient(180deg, #eff6ff 0%, #f8fafc 100%)" if is_passed else "linear-gradient(180deg, #fef2f2 0%, #fffafb 100%)"
    pill_bg = "#16a34a" if is_passed else "#dc2626"
    result_card_bg = "#ecfdf5" if is_passed else "#fef2f2"
    result_card_border = "#a7f3d0" if is_passed else "#fecaca"
    result_text_color = "#15803d" if is_passed else "#b91c1c"
    rate_card_bg = "#eff6ff" if is_passed else "#fff7ed"
    rate_card_border = "#bfdbfe" if is_passed else "#fed7aa"

    now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")
    now_short = datetime.now(IST).strftime("%b %d, %Y %H:%M:%S IST")
    run_url = git_info.get("run_url", "https://github.com/Saravanan0908/ChartApps-Team_Tracker_Reg/actions")
    artifacts_url = f"{run_url}#artifacts" if "/runs/" in run_url else run_url

    repo_esc = esc(str(git_info.get("repo", "")))
    branch_esc = esc(str(git_info.get("branch", "main")))
    sha_esc = esc(str(git_info.get("commit_sha", "Local")))
    event_esc = esc(str(git_info.get("event", "manual")).replace("_", " ").title())
    env_label = "CI / QA" if os.environ.get("CI") else "QA"

    # Compute Pass Rate accurately across suites/steps
    suites = results.get("suites") or []
    scenario_count = len(suites) if suites else max(int(results.get("total", 1) or 1), 1)
    if suites:
        total_steps_sum = sum(int(s.get("total_steps", 0) or 0) for s in suites)
        passed_steps_sum = sum(int(s.get("passed_count", 0) or 0) for s in suites)
        pass_rate_pct = int(round((passed_steps_sum / total_steps_sum) * 100)) if total_steps_sum > 0 else (100 if is_passed else 0)
    else:
        total_t = max(int(results.get("total", 1) or 1), 1)
        failed_t = int(results.get("failures", 0) or 0) + int(results.get("errors", 0) or 0)
        passed_t = max(total_t - failed_t, 0)
        pass_rate_pct = int(round((passed_t / total_t) * 100))
    if not is_passed and pass_rate_pct == 100:
        pass_rate_pct = 0
    rate_text_color = "#0369a1" if pass_rate_pct == 100 else ("#b45309" if pass_rate_pct >= 50 else "#b91c1c")

    try:
        duration_display = f"{float(results.get('duration', '0.0')):.2f}s"
    except Exception:
        duration_display = f"{esc(str(results.get('duration', '0.0')))}s"

    scenarios_label = f"{scenario_count} {'Test' if scenario_count == 1 else 'Tests'}"

    # 1. Regression Scenarios Cards
    scenario_cards = []
    if suites:
        for idx, suite in enumerate(suites):
            s_name = esc(str(suite.get("suite", f"Scenario {idx + 1}")))
            s_failed = int(suite.get("failed_count", 0) or 0)
            s_total = int(suite.get("total_steps", 0) or 0)
            s_passed_steps = int(suite.get("passed_count", 0) or 0)
            s_has_skip = any(str(st.get("status", "")).upper() == "SKIPPED" for st in suite.get("steps", []))
            s_pass = s_failed == 0 and not s_has_skip
            if s_pass:
                s_color, s_badge_bg, s_badge_col, s_badge_txt, s_icon_bg = "#10b981", "#dcfce7", "#15803d", "&#10003; PASSED", "#ecfdf5"
            elif s_failed == 0 and s_has_skip:
                s_color, s_badge_bg, s_badge_col, s_badge_txt, s_icon_bg = "#f59e0b", "#fef3c7", "#b45309", "&ndash; SKIPPED", "#fffbeb"
            else:
                s_color, s_badge_bg, s_badge_col, s_badge_txt, s_icon_bg = "#ef4444", "#fee2e2", "#b91c1c", "&#10005; FAILED", "#fef2f2"

            scenario_cards.append(f"""
            <table width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-bottom: 10px; background: #ffffff; border: 1px solid #e2e8f0; border-left: 4px solid {s_color}; border-radius: 8px;">
              <tr>
                <td style="padding: 12px 14px; width: 38px; vertical-align: middle;">
                  <div style="width: 30px; height: 30px; line-height: 30px; text-align: center; border-radius: 6px; background: {s_icon_bg}; color: {s_color}; font-size: 14px; font-weight: 700;">{idx + 1}</div>
                </td>
                <td style="padding: 12px 6px; vertical-align: middle;">
                  <div style="font-size: 14px; font-weight: 700; color: #0f172a; margin-bottom: 2px;">{s_name}</div>
                  <div style="font-size: 12px; color: #64748b;">Steps Verified: <strong style="color: #334155;">{s_passed_steps}/{s_total}</strong> completed</div>
                </td>
                <td style="padding: 12px 14px; text-align: right; vertical-align: middle; width: 110px;">
                  <span style="display: inline-block; padding: 4px 12px; border-radius: 9999px; font-size: 11px; font-weight: 700; background: {s_badge_bg}; color: {s_badge_col}; letter-spacing: 0.3px;">{s_badge_txt}</span>
                </td>
              </tr>
            </table>
            """)
    else:
        default_scenarios = [
            {"title": "Scenario 1: Existing App (Team Tracker)", "desc": "Dashboard navigation, task entry, toast confirmation, spreadsheet verification"},
            {"title": "Scenario 2: New App Creation & Workflow", "desc": "App creation, Google OAuth consent, sheet picker, blocks, end-user verification, cleanup"},
        ]
        for idx, sc in enumerate(default_scenarios):
            s_color = "#10b981" if is_passed else "#ef4444"
            s_badge_bg = "#dcfce7" if is_passed else "#fee2e2"
            s_badge_col = "#15803d" if is_passed else "#b91c1c"
            s_badge_txt = "&#10003; PASSED" if is_passed else "&#10005; FAILED"
            s_icon_bg = "#ecfdf5" if is_passed else "#fef2f2"
            scenario_cards.append(f"""
            <table width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-bottom: 10px; background: #ffffff; border: 1px solid #e2e8f0; border-left: 4px solid {s_color}; border-radius: 8px;">
              <tr>
                <td style="padding: 12px 14px; width: 38px; vertical-align: middle;">
                  <div style="width: 30px; height: 30px; line-height: 30px; text-align: center; border-radius: 6px; background: {s_icon_bg}; color: {s_color}; font-size: 14px; font-weight: 700;">{idx + 1}</div>
                </td>
                <td style="padding: 12px 6px; vertical-align: middle;">
                  <div style="font-size: 14px; font-weight: 700; color: #0f172a; margin-bottom: 2px;">{esc(sc['title'])}</div>
                  <div style="font-size: 12px; color: #64748b;">{esc(sc['desc'])}</div>
                </td>
                <td style="padding: 12px 14px; text-align: right; vertical-align: middle; width: 110px;">
                  <span style="display: inline-block; padding: 4px 12px; border-radius: 9999px; font-size: 11px; font-weight: 700; background: {s_badge_bg}; color: {s_badge_col}; letter-spacing: 0.3px;">{s_badge_txt}</span>
                </td>
              </tr>
            </table>
            """)

    scenario_matrix_html = f"""
    <div style="margin-top: 22px;">
      <div style="font-size: 15px; font-weight: 700; color: #0f172a; margin-bottom: 10px;">Regression Scenarios</div>
      {''.join(scenario_cards)}
    </div>
    """

    # 2. Overall Status Callout Box (Pass or Fail)
    if is_passed:
        status_callout_html = f"""
        <table width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-top: 14px; background: #ecfdf5; border: 1px solid #a7f3d0; border-left: 4px solid #10b981; border-radius: 8px;">
          <tr>
            <td style="padding: 14px 12px 14px 16px; width: 36px; vertical-align: top;">
              <div style="width: 28px; height: 28px; line-height: 28px; text-align: center; border-radius: 50%; background: #16a34a; color: #ffffff; font-size: 14px; font-weight: 700;">&#10003;</div>
            </td>
            <td style="padding: 14px 16px 14px 4px; vertical-align: top;">
              <div style="font-size: 14px; font-weight: 700; color: #065f46; margin-bottom: 4px;">All Regression Checks Succeeded</div>
              <div style="font-size: 12.5px; line-height: 1.5; color: #047857;">
                All automated regression scenarios for ChartApps executed successfully. Key workflows, form submissions, and spreadsheet validations passed with zero failures.
              </div>
            </td>
          </tr>
        </table>
        """
    else:
        vid_note = (
            f"A 20-second failure recording (<code>{esc(video_filename)}</code>) and failure screenshot are attached and archived in GitHub Actions artifacts."
            if video_filename
            else "Review the failure trace, captured screenshot, and GitHub Actions artifacts below for root-cause details."
        )
        status_callout_html = f"""
        <table width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-top: 14px; background: #fef2f2; border: 1px solid #fecaca; border-left: 4px solid #ef4444; border-radius: 8px;">
          <tr>
            <td style="padding: 14px 12px 14px 16px; width: 36px; vertical-align: top;">
              <div style="width: 28px; height: 28px; line-height: 28px; text-align: center; border-radius: 50%; background: #dc2626; color: #ffffff; font-size: 14px; font-weight: 700;">&#10005;</div>
            </td>
            <td style="padding: 14px 16px 14px 4px; vertical-align: top;">
              <div style="font-size: 14px; font-weight: 700; color: #991b1b; margin-bottom: 4px;">Regression Checks Detected Failures</div>
              <div style="font-size: 12.5px; line-height: 1.5; color: #b91c1c; margin-bottom: 10px;">{vid_note}</div>
              <a href="{artifacts_url}" target="_blank" style="display: inline-block; padding: 7px 14px; background: #dc2626; color: #ffffff; text-decoration: none; border-radius: 6px; font-size: 12px; font-weight: 700;">Download Failure Video &amp; Artifacts</a>
            </td>
          </tr>
        </table>
        """

    # 3. Failure Details & Screenshot HTML (shown only on failure)
    failure_html = ""
    if not is_passed and results.get("failure_details"):
        fail_blocks = []
        for f in results["failure_details"]:
            msg = esc(str(f.get("message", "Failure")))
            trace = esc(str(f.get("trace", "")))
            fail_blocks.append(f"""
            <div style="background: #fff1f2; border: 1px solid #fecdd3; border-radius: 8px; padding: 14px; margin-bottom: 10px;">
              <div style="font-weight: 700; color: #be123c; font-size: 13px; margin-bottom: 8px;">{msg}</div>
              {f'<pre style="background: #0f172a; color: #fca5a5; padding: 12px; border-radius: 6px; font-size: 11.5px; overflow-x: auto; white-space: pre-wrap; font-family: Consolas, monospace; margin: 0;">{trace}</pre>' if trace else ''}
            </div>
            """)
        failure_html = f"""
        <div style="margin-top: 22px;">
          <div style="font-size: 15px; font-weight: 700; color: #991b1b; margin-bottom: 10px;">Failure Analysis &amp; Log</div>
          {''.join(fail_blocks)}
        </div>
        """

    screenshot_html = ""
    if not is_passed and screenshot_cid:
        screenshot_html = f"""
        <div style="margin-top: 20px; padding: 16px; background: #ffffff; border: 1px solid #fca5a5; border-top: 3px solid #ef4444; border-radius: 8px;">
          <table width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-bottom: 10px;">
            <tr>
              <td style="font-size: 14px; font-weight: 700; color: #991b1b;">Failure Area Screenshot</td>
              <td style="text-align: right;"><a href="{artifacts_url}" target="_blank" style="font-size: 12px; font-weight: 600; color: #2563eb; text-decoration: none;">View in Artifacts &rarr;</a></td>
            </tr>
          </table>
          <div style="text-align: center;">
            <img src="cid:{screenshot_cid}" alt="Failure Area Screenshot" style="max-width: 100%; height: auto; border-radius: 6px; border: 1px solid #e2e8f0;" />
          </div>
        </div>
        """

    # 4. Step-by-Step Verification Table per Suite
    checklist_sections = []
    for suite in suites:
        s_title = esc(str(suite.get("suite", "Scenario Checklist")))
        s_steps = suite.get("steps", [])
        step_rows = []
        for s in s_steps:
            s_num = int(s.get("step", 0) or 0)
            s_desc = esc(str(s.get("desc", "")))
            s_status = str(s.get("status", "PASSED")).upper()
            s_passed = s_status == "PASSED"
            s_skipped = s_status == "SKIPPED"
            icon = "&#10003;" if s_passed else ("&ndash;" if s_skipped else "&#10005;")
            circle_bg = "#16a34a" if s_passed else ("#d97706" if s_skipped else "#dc2626")
            pill_bg_row = "#dcfce7" if s_passed else ("#fef3c7" if s_skipped else "#fee2e2")
            pill_col_row = "#15803d" if s_passed else ("#b45309" if s_skipped else "#b91c1c")
            step_rows.append(f"""
            <tr style="border-bottom: 1px solid #f1f5f9;">
              <td style="padding: 10px 12px; width: 54px; text-align: center; vertical-align: middle;">
                <span style="display: inline-block; width: 20px; height: 20px; line-height: 20px; border-radius: 50%; background: {circle_bg}; color: #ffffff; font-size: 11px; font-weight: 700; text-align: center;">{icon}</span>
              </td>
              <td style="padding: 10px 10px; font-weight: 600; color: #475569; width: 72px; font-size: 12.5px; white-space: nowrap;">Step {s_num:02d}</td>
              <td style="padding: 10px 10px; color: #1e293b; font-size: 12.5px;">{s_desc}</td>
              <td style="padding: 10px 12px; text-align: right; width: 90px;">
                <span style="display: inline-block; padding: 3px 10px; border-radius: 9999px; font-size: 10.5px; font-weight: 700; background: {pill_bg_row}; color: {pill_col_row}; letter-spacing: 0.4px;">{esc(s_status)}</span>
              </td>
            </tr>
            """)
        checklist_sections.append(f"""
        <div style="margin-bottom: 14px; background: #ffffff; border: 1px solid #e2e8f0; border-radius: 8px; overflow: hidden;">
          <div style="background: #f8fafc; padding: 10px 14px; border-bottom: 1px solid #e2e8f0; font-weight: 700; font-size: 13px; color: #0f172a;">
            Checklist: {s_title}
          </div>
          <table width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse: collapse;">
            <thead>
              <tr style="background: #f1f5f9; text-align: left; font-size: 11px; font-weight: 700; color: #64748b; text-transform: uppercase;">
                <th style="padding: 8px 12px; text-align: center; width: 54px;">Status</th>
                <th style="padding: 8px 10px; width: 72px;">Step</th>
                <th style="padding: 8px 10px;">Verification Step</th>
                <th style="padding: 8px 12px; text-align: right; width: 90px;">Result</th>
              </tr>
            </thead>
            <tbody>
              {''.join(step_rows)}
            </tbody>
          </table>
        </div>
        """)

    checklist_html = f"""
    <div style="margin-top: 22px;">
      <div style="font-size: 15px; font-weight: 700; color: #0f172a; margin-bottom: 10px;">Step-by-Step Verification</div>
      {''.join(checklist_sections)}
    </div>
    """ if checklist_sections else ""

    html = f"""<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>ChartApps Automation Report - {status_text}</title>
</head>
<body style="margin: 0; padding: 20px 12px; background-color: #f1f5f9; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; color: #0f172a;">
  <table width="100%" cellpadding="0" cellspacing="0" border="0">
    <tr>
      <td align="center">
        <table width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width: 740px; background: #ffffff; border: 1px solid #e2e8f0; border-radius: 14px; overflow: hidden; box-shadow: 0 4px 16px rgba(15, 23, 42, 0.06);">

          <!-- Top Brand Bar -->
          <tr>
            <td style="padding: 14px 22px; background: #ffffff; border-bottom: 1px solid #e2e8f0;">
              <table width="100%" cellpadding="0" cellspacing="0" border="0">
                <tr>
                  <td style="vertical-align: middle;">
                    <span style="display: inline-block; width: 24px; height: 24px; line-height: 24px; text-align: center; border-radius: 6px; background: #2563eb; color: #ffffff; font-weight: 800; font-size: 13px; vertical-align: middle; margin-right: 8px;">C</span>
                    <span style="font-size: 15px; font-weight: 800; color: #0f172a; vertical-align: middle;">ChartApps</span>
                    <span style="color: #cbd5e1; margin: 0 8px; vertical-align: middle;">|</span>
                    <span style="font-size: 13px; font-weight: 500; color: #475569; vertical-align: middle;">Automation Test Report</span>
                  </td>
                  <td style="text-align: right; vertical-align: middle;">
                    <span style="display: inline-block; padding: 4px 10px; border-radius: 9999px; background: #ecfdf5; border: 1px solid #a7f3d0; color: #15803d; font-size: 11px; font-weight: 700; margin-right: 6px;">Playwright</span>
                    <span style="display: inline-block; padding: 4px 10px; border-radius: 9999px; background: #f5f3ff; border: 1px solid #ddd6fe; color: #6d28d9; font-size: 11px; font-weight: 700;">Allure Report</span>
                  </td>
                </tr>
              </table>
            </td>
          </tr>

          <!-- Hero Banner -->
          <tr>
            <td style="padding: 24px 22px 18px; background: {hero_bg}; text-align: center; border-bottom: 1px solid #e2e8f0;">
              <div style="margin-bottom: 12px;">
                <span style="display: inline-block; padding: 5px 18px; border-radius: 9999px; background: {pill_bg}; color: #ffffff; font-size: 12px; font-weight: 800; letter-spacing: 0.8px;">{status_symbol} {status_text}</span>
              </div>
              <div style="font-size: 24px; font-weight: 800; color: #0f172a; letter-spacing: -0.3px;">ChartApps Regression Suite</div>
              <div style="font-size: 13.5px; color: #475569; margin-top: 4px;">Existing App (Team Tracker) &amp; New App Creation Workflows</div>
              <div style="font-size: 11.5px; color: #64748b; margin-top: 10px;">
                Executed: <strong style="color: #334155;">{now_short}</strong>
                &nbsp;&middot;&nbsp; Build: <strong style="color: #334155;">{event_esc}</strong>
                &nbsp;&middot;&nbsp; Branch: <strong style="color: #334155;">{branch_esc} ({sha_esc})</strong>
              </div>
            </td>
          </tr>

          <!-- Main Content Body -->
          <tr>
            <td style="padding: 20px 22px 24px;">

              <!-- 4 Metric Cards -->
              <table width="100%" cellpadding="0" cellspacing="0" border="0" style="table-layout: fixed; margin-bottom: 18px;">
                <tr>
                  <td style="padding-right: 6px; width: 25%;">
                    <div style="background: {result_card_bg}; border: 1px solid {result_card_border}; border-radius: 10px; padding: 12px 10px;">
                      <div style="font-size: 11px; font-weight: 600; color: #64748b;">Result</div>
                      <div style="font-size: 16px; font-weight: 800; color: {result_text_color}; margin-top: 3px;">{status_symbol} {status_text}</div>
                    </div>
                  </td>
                  <td style="padding: 0 3px; width: 25%;">
                    <div style="background: #eff6ff; border: 1px solid #bfdbfe; border-radius: 10px; padding: 12px 10px;">
                      <div style="font-size: 11px; font-weight: 600; color: #64748b;">Duration</div>
                      <div style="font-size: 16px; font-weight: 800; color: #0f172a; margin-top: 3px;">{duration_display}</div>
                    </div>
                  </td>
                  <td style="padding: 0 3px; width: 25%;">
                    <div style="background: #f5f3ff; border: 1px solid #ddd6fe; border-radius: 10px; padding: 12px 10px;">
                      <div style="font-size: 11px; font-weight: 600; color: #64748b;">Scenarios</div>
                      <div style="font-size: 16px; font-weight: 800; color: #0f172a; margin-top: 3px;">{scenarios_label}</div>
                    </div>
                  </td>
                  <td style="padding-left: 6px; width: 25%;">
                    <div style="background: {rate_card_bg}; border: 1px solid {rate_card_border}; border-radius: 10px; padding: 12px 10px;">
                      <div style="font-size: 11px; font-weight: 600; color: #64748b;">Pass Rate</div>
                      <div style="font-size: 16px; font-weight: 800; color: {rate_text_color}; margin-top: 3px;">{pass_rate_pct}%</div>
                    </div>
                  </td>
                </tr>
              </table>

              <!-- Action Buttons -->
              <div style="text-align: center; margin-bottom: 20px;">
                <a href="{run_url}" target="_blank" style="display: inline-block; background: #2563eb; color: #ffffff; padding: 10px 18px; margin: 4px 5px; border-radius: 8px; text-decoration: none; font-weight: 700; font-size: 12.5px;">View Full Test &amp; Allure Report</a>
                <a href="{artifacts_url}" target="_blank" style="display: inline-block; background: #ffffff; color: #0f172a; border: 1px solid #cbd5e1; padding: 9px 18px; margin: 4px 5px; border-radius: 8px; text-decoration: none; font-weight: 700; font-size: 12.5px;">Download Allure &amp; Video Artifacts</a>
              </div>

              <!-- Run Details Card -->
              <div style="background: #ffffff; border: 1px solid #e2e8f0; border-radius: 10px; overflow: hidden;">
                <div style="background: #f8fafc; padding: 10px 14px; border-bottom: 1px solid #e2e8f0; font-size: 13px; font-weight: 700; color: #0f172a;">
                  Run Details
                </div>
                <table width="100%" cellpadding="0" cellspacing="0" border="0" style="font-size: 12px; color: #334155;">
                  <tr>
                    <td style="padding: 9px 14px; width: 50%; border-bottom: 1px solid #f1f5f9;">
                      <span style="color: #64748b; font-weight: 600;">Repository:</span><br/>
                      <span style="color: #0f172a; font-weight: 600;">{repo_esc}</span>
                    </td>
                    <td style="padding: 9px 14px; width: 50%; border-bottom: 1px solid #f1f5f9; border-left: 1px solid #f1f5f9;">
                      <span style="color: #64748b; font-weight: 600;">Branch / Commit:</span><br/>
                      <code style="background: #f1f5f9; padding: 1px 6px; border-radius: 4px; color: #0f172a;">{branch_esc}</code> ({sha_esc})
                    </td>
                  </tr>
                  <tr>
                    <td style="padding: 9px 14px; border-bottom: 1px solid #f1f5f9;">
                      <span style="color: #64748b; font-weight: 600;">Executed At:</span><br/>
                      <span style="color: #0f172a;">{now_str} IST (Asia/Kolkata)</span>
                    </td>
                    <td style="padding: 9px 14px; border-bottom: 1px solid #f1f5f9; border-left: 1px solid #f1f5f9;">
                      <span style="color: #64748b; font-weight: 600;">Trigger &amp; Environment:</span><br/>
                      <span style="color: #0f172a;">{event_esc}</span> &nbsp;
                      <span style="display: inline-block; padding: 1px 8px; border-radius: 9999px; background: #e0f2fe; color: #0369a1; font-size: 10.5px; font-weight: 700;">{env_label}</span>
                    </td>
                  </tr>
                  <tr>
                    <td style="padding: 9px 14px;">
                      <span style="color: #64748b; font-weight: 600;">Daily Auto-Schedule:</span><br/>
                      <span style="color: #0f172a;">11:00 AM IST &amp; 6:00 PM IST (05:30 &amp; 12:30 UTC)</span>
                    </td>
                    <td style="padding: 9px 14px; border-left: 1px solid #f1f5f9;">
                      <span style="color: #64748b; font-weight: 600;">Video &amp; Artifacts:</span><br/>
                      <a href="{artifacts_url}" target="_blank" style="color: #2563eb; text-decoration: none; font-weight: 600;">Download Videos &amp; Screenshots &rarr;</a>
                    </td>
                  </tr>
                </table>
              </div>

              {scenario_matrix_html}
              {status_callout_html}
              {failure_html}
              {screenshot_html}
              {checklist_html}

              <div style="margin-top: 24px; padding-top: 14px; border-top: 1px solid #e2e8f0; text-align: center; color: #94a3b8; font-size: 11.5px;">
                Automated regression alert powered by Playwright, Allure &amp; GitHub Actions CI/CD.
              </div>

            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""
    return html


def send_notification() -> None:
    """Main dispatch function to assemble and send email."""
    smtp_user = os.environ.get("EMAIL_USERNAME") or os.environ.get("SMTP_USER") or ""
    smtp_pass = os.environ.get("EMAIL_PASSWORD") or os.environ.get("SMTP_PASS") or ""
    email_to = os.environ.get("EMAIL_TO") or "saravanans@objectways.com"
    smtp_server = os.environ.get("SMTP_SERVER") or "smtp.gmail.com"
    raw_port = os.environ.get("SMTP_PORT") or "587"
    try:
        smtp_port = int(raw_port)
    except Exception:
        smtp_port = 587

    results = parse_test_results()
    git_info = get_git_info()
    is_passed = results["is_passed"]

    screenshots = find_screenshots() if not is_passed else []
    videos = find_videos() if not is_passed else []
    video_to_attach = None
    if not is_passed and videos:
        # Trim latest video to last 20 seconds
        video_to_attach = trim_video_to_last_n_seconds(videos[0], max_seconds=20)
    elif is_passed:
        # Clean up video files on pass
        clean_passed_videos()

    subject_status = "PASSED" if is_passed else "FAILED"
    subject = f"[{subject_status}] ChartApps Regression Suite - {git_info['branch']} ({results['duration']}s)"

    print("=" * 65)
    print(f"[EMAIL] Test Result Status: {subject_status}")
    if not is_passed:
        print(f"[EMAIL] Found {len(screenshots)} failure screenshot(s)")
        print(f"[EMAIL] Failure video attached: {video_to_attach.name if video_to_attach else 'None'}")
    else:
        print(f"[EMAIL] All tests PASSED! Video/screenshot attachments suppressed; checklist report generated.")
    print("=" * 65)

    if not smtp_user or not smtp_pass:
        print("[NOTICE] Email credentials (EMAIL_USERNAME / EMAIL_PASSWORD) are not configured in environment.")
        print("[NOTICE] Skipping email delivery for this run.")
        return

    recipients = [e.strip() for e in email_to.split(",") if e.strip()]
    if not recipients:
        print("[WARNING] No recipients specified. Skipping email.")
        return

    msg = MIMEMultipart("related")
    msg["Subject"] = subject
    msg["From"] = f"ChartApps CI/CD <{smtp_user}>"
    msg["To"] = ", ".join(recipients)

    screenshot_cid = "failure_screenshot" if (not is_passed and screenshots) else ""
    video_filename = video_to_attach.name if (not is_passed and video_to_attach) else ""
    html_content = build_email_html(results, git_info, screenshot_cid=screenshot_cid, video_filename=video_filename)

    msg_alt = MIMEMultipart("alternative")
    msg.attach(msg_alt)
    msg_alt.attach(MIMEText(html_content, "html", "utf-8"))

    # ONLY attach screenshot and video IF FAILED
    if not is_passed:
        if screenshots:
            primary_screenshot = screenshots[0]
            try:
                with open(primary_screenshot, "rb") as img_f:
                    img_data = img_f.read()
                    img = MIMEImage(img_data)
                    img.add_header("Content-ID", f"<{screenshot_cid}>")
                    img.add_header("Content-Disposition", "inline", filename=primary_screenshot.name)
                    msg.attach(img)
                    print(f"[INFO] Embedded inline screenshot: {primary_screenshot.name}")
            except Exception as e:
                print(f"[WARNING] Could not embed screenshot {primary_screenshot}: {e}")

            for sc in screenshots:
                try:
                    with open(sc, "rb") as sc_file:
                        part = MIMEBase("application", "octet-stream")
                        part.set_payload(sc_file.read())
                        encoders.encode_base64(part)
                        part.add_header("Content-Disposition", f'attachment; filename="{sc.name}"')
                        msg.attach(part)
                        print(f"[INFO] Attached screenshot file: {sc.name}")
                except Exception as e:
                    print(f"[WARNING] Could not attach screenshot {sc}: {e}")

        if video_to_attach and video_to_attach.exists():
            try:
                with open(video_to_attach, "rb") as vid_file:
                    v_mime = "video/mp4" if video_to_attach.suffix == ".mp4" else "video/webm"
                    main_t, sub_t = v_mime.split("/")
                    part = MIMEBase(main_t, sub_t)
                    part.set_payload(vid_file.read())
                    encoders.encode_base64(part)
                    part.add_header("Content-Disposition", f'attachment; filename="failure_run_last20s{video_to_attach.suffix}"')
                    msg.attach(part)
                    print(f"[INFO] Attached last 20s failure video: {video_to_attach.name}")
            except Exception as e:
                print(f"[WARNING] Could not attach failure video {video_to_attach}: {e}")

    try:
        if smtp_port == 465:
            with smtplib.SMTP_SSL(smtp_server, smtp_port, timeout=30) as server:
                server.login(smtp_user, smtp_pass)
                server.send_message(msg)
        else:
            with smtplib.SMTP(smtp_server, smtp_port, timeout=30) as server:
                server.ehlo()
                server.starttls()
                server.ehlo()
                server.login(smtp_user, smtp_pass)
                server.send_message(msg)
        print(f"[SUCCESS] Email notification sent to: {', '.join(recipients)}")
    except Exception as e:
        print(f"[ERROR] Failed to send email notification via {smtp_server}:{smtp_port}: {e}")


if __name__ == "__main__":
    send_notification()
