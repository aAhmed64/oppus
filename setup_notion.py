"""Run once: creates the Opportunities database inside a Notion page you choose.

Usage:
    python setup_notion.py <PARENT_PAGE_ID>

Then copy the printed database ID into your .env as NOTION_DATABASE_ID.
"""
import json
import os
import sys

import requests
from dotenv import load_dotenv

load_dotenv()

NOTION_TOKEN = os.environ["NOTION_TOKEN"]
HEADERS = {
    "Authorization": f"Bearer {NOTION_TOKEN}",
    "Notion-Version": "2022-06-28",
    "Content-Type": "application/json",
}

with open(os.path.join(os.path.dirname(__file__), "profile.json"), encoding="utf-8") as f:
    PROFILE = json.load(f)

COLORS = ["blue", "green", "purple", "orange", "pink", "yellow", "red", "gray", "brown"]

COUNTDOWN_FORMULA = (
    'if(empty(prop("Deadline")), "No deadline", '
    'if(dateBetween(prop("Deadline"), now(), "days") < 0, "Expired", '
    'format(dateBetween(prop("Deadline"), now(), "days")) + " days left"))'
)


def main(parent_page_id: str) -> None:
    body = {
        "parent": {"type": "page_id", "page_id": parent_page_id},
        "title": [{"type": "text", "text": {"content": "Opportunities"}}],
        "properties": {
            "Name": {"title": {}},
            "Link": {"url": {}},
            "Description": {"rich_text": {}},
            "Deadline": {"date": {}},
            "Countdown": {"formula": {"expression": COUNTDOWN_FORMULA}},
            "Group": {
                "select": {
                    "options": [
                        {"name": g, "color": COLORS[i % len(COLORS)]}
                        for i, g in enumerate(PROFILE["groups"])
                    ]
                }
            },
            "Priority": {
                "select": {
                    "options": [
                        {"name": "High", "color": "red"},
                        {"name": "Medium", "color": "yellow"},
                        {"name": "Low", "color": "gray"},
                    ]
                }
            },
            "Why this priority": {"rich_text": {}},
            "Status": {
                "select": {
                    "options": [
                        {"name": "To apply", "color": "blue"},
                        {"name": "Applied", "color": "green"},
                        {"name": "Skipped", "color": "gray"},
                    ]
                }
            },
        },
    }
    r = requests.post("https://api.notion.com/v1/databases", headers=HEADERS, json=body, timeout=30)
    if r.status_code != 200:
        print("Failed:", r.status_code, r.text)
        sys.exit(1)
    data = r.json()
    print("Database created!")
    print("NOTION_DATABASE_ID =", data["id"])
    print("URL:", data.get("url"))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(1)
    main(sys.argv[1])
