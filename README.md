# Cafeteria Menu Manager

A Python/Flask web app for managing and displaying a cafeteria's daily menu, built to demonstrate vibe-coded development alongside solid app structure, data handling, and version control practices.

**Website:** https://karaxox.pythonanywhere.com
(The website runs an earlier version of this code.)

## What it does

- Digitizes a cafeteria's menu and lets management print a custom menu daily
- Builds a fixed-price complex lunch menu
- Keeps track of bakery items bought and sold, with statistics showing which ones make a profit or a loss
- Exports bakery records as CSV files that open in Excel
- Lets staff add, edit, and organize daily dish listings
- Lets the admin keep daily notes of what has been done and what needs doing
- Has a customizable checklist for employees to complete before closing
- Tracks pending reminders and items that are low in supply

## My main goal

I created this because I was bored. My goal was to strengthen my understanding of web architecture and app development through a real-life problem. I used AI to vibe-code and implement my ideas, but the core skeleton was created by me.

## Tech stack

- **Backend:** Flask (Python)
- **Database:** SQLite
- **Frontend:** HTML, CSS, Bootstrap 5
- **Authentication:** Flask-Login
- **Deployment:** PythonAnywhere

## Run it yourself

1. `pip install -r requirements.txt`
2. Copy `.env.example` to `.env` and fill it in
3. `python seed.py` (optional, loads a starter dish list)
4. `python app.py`, then open http://localhost:5000

For a view-only demo login, set the demo username to `demo` and use a hash of the password `guestpass`.

See `DEPLOY.md` for updating a live site.
