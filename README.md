# Opportunity Bot (Telegram -> free AI -> Notion)

Send the bot a link and/or text about a student opportunity. If your message already contains the details it uses them as they are; if it is just a short message with a link, it reads the page. It extracts the details, picks a group and a priority based on your profile, and adds a row to your Notion database.

Each row gets: Name, Link, Description, Deadline, Countdown (auto-updating formula, e.g. "12 days left" / "Expired"), Group, Priority, Why this priority, Status.

## Setup (about 15 minutes)

1. **Edit `profile.json`**: fill in `about_me`, adjust `priority_rules` and `groups`. The better this is, the better the priorities.
2. **Telegram bot**: message @BotFather, send `/newbot`, copy the token.
3. **Free AI**: pick one in `.env.example`. Gemini or Groq free tiers need only a free API key and have daily limits that are far more than a few messages a day. Ollama runs on your own computer and has no limits, but that computer must stay on.
4. **Notion integration**: go to notion.so/my-integrations, create an internal integration, copy the secret. Create an empty Notion page (e.g. "Opportunities hub"), click ... > Connections > add your integration. The page ID is the last 32 characters of its URL.
5. Copy `.env.example` to `.env` and fill in the values (leave `NOTION_DATABASE_ID` and `ALLOWED_TELEGRAM_USER_ID` for now).
6. Install and create the database:
   ```
   pip install -r requirements.txt
   python setup_notion.py <PARENT_PAGE_ID>
   ```
   Paste the printed database ID into `.env`.
7. Start the bot once (`python bot.py`), send it `/start`, and it will tell you your Telegram ID. Put it in `ALLOWED_TELEGRAM_USER_ID`, then restart. This keeps the bot private to you.
8. Send it an opportunity. Done.

## Keeping it running
`python bot.py` must stay running. Free options: Railway, Render, Fly.io, or a Raspberry Pi / spare PC.

## Notes
- If a page needs a login or is built with heavy JavaScript (e.g. some Instagram/LinkedIn posts), the bot can't read it. Paste the post text together with the link instead.
- Tip: add Notion views sorted by Deadline and filtered by Priority = High, Status = To apply.
- WhatsApp: possible later through Twilio or the Meta WhatsApp Cloud API, but it requires business verification. Only the "receive message" part changes; the analysis and Notion code can be reused.
