#!/usr/bin/env bash
set -euo pipefail

BRANCH="web-m3u-manager"
COMMIT_MSG="Add web M3U manager (Flask + SQLite)"

# run from repo root
if [ ! -d ".git" ]; then
  echo "Error: please run this script from the root of your git repository (it must have an origin remote)."
  exit 1
fi

# create branch if not exists, otherwise checkout it
if git rev-parse --verify "$BRANCH" >/dev/null 2>&1; then
  git checkout "$BRANCH"
else
  git checkout -b "$BRANCH"
fi

# create directories
mkdir -p templates
mkdir -p .github/workflows

echo "Creating files..."

cat > app.py <<'EOF'
from flask import Flask, render_template, request, redirect, url_for, send_file, flash
from flask_sqlalchemy import SQLAlchemy
import os
import io
import asyncio
from datetime import datetime
from models import db, Channel
import checkers

app = Flask(__name__)
app.config['SQLALCHEMY_DATABASE_URI'] = os.environ.get('DATABASE_URL', 'sqlite:///channels.db')
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.secret_key = os.environ.get('FLASK_SECRET', 'devsecret')

db.init_app(app)

@app.before_first_request
def create_tables():
    db.create_all()

@app.route('/')
def index():
    channels = Channel.query.order_by(Channel.id).all()
    return render_template('index.html', channels=channels)

@app.route('/add', methods=['GET','POST'])
def add_channel():
    if request.method == 'POST':
        name = request.form.get('name')
        country = request.form.get('country')
        category = request.form.get('category')
        url = request.form.get('url')
        ch = Channel(name=name, country=country, category=category, url=url)
        db.session.add(ch)
        db.session.commit()
        flash('Channel added')
        return redirect(url_for('index'))
    return render_template('edit.html', channel=None)

@app.route('/edit/<int:ch_id>', methods=['GET','POST'])
def edit_channel(ch_id):
    ch = Channel.query.get_or_404(ch_id)
    if request.method == 'POST':
        ch.name = request.form.get('name')
        ch.country = request.form.get('country')
        ch.category = request.form.get('category')
        ch.url = request.form.get('url')
        db.session.commit()
        flash('Channel updated')
        return redirect(url_for('index'))
    return render_template('edit.html', channel=ch)

@app.route('/delete/<int:ch_id>', methods=['POST'])
def delete_channel(ch_id):
    ch = Channel.query.get_or_404(ch_id)
    db.session.delete(ch)
    db.session.commit()
    flash('Channel deleted')
    return redirect(url_for('index'))

@app.route('/import', methods=['GET','POST'])
def import_m3u():
    if request.method == 'POST':
        f = request.files.get('file')
        if not f:
            flash('No file')
            return redirect(url_for('import_m3u'))
        text = f.read().decode('utf-8', errors='ignore')
        # simple parser: lines starting with #EXTINF contain name, next line is URL
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        i = 0
        added = 0
        while i < len(lines):
            if lines[i].startswith('#EXTINF'):
                try:
                    name = lines[i].split(',',1)[1]
                    url = lines[i+1]
                    ch = Channel(name=name, url=url)
                    db.session.add(ch)
                    added += 1
                    i += 2
                except Exception:
                    i +=1
            else:
                i +=1
        db.session.commit()
        flash(f'Imported {added} entries')
        return redirect(url_for('index'))
    return render_template('import.html')

@app.route('/export')
def export_m3u():
    channels = Channel.query.order_by(Channel.id).all()
    out = io.StringIO()
    out.write('#EXTM3U\n')
    for ch in channels:
        name = ch.name or ch.url
        out.write(f'#EXTINF:-1,{name}\n')
        out.write(f'{ch.url}\n')
    out.seek(0)
    return send_file(io.BytesIO(out.getvalue().encode('utf-8')),
                     mimetype='audio/x-mpegurl',
                     as_attachment=True,
                     download_name='channels.m3u')

@app.route('/check/<int:ch_id>', methods=['POST'])
def check_one(ch_id):
    ch = Channel.query.get_or_404(ch_id)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    res = loop.run_until_complete(checkers.check_url_full(ch.url))
    ch.status = 'ok' if res['ok'] else 'bad'
    ch.last_checked = datetime.utcnow()
    ch.last_error = res.get('error') or ''
    db.session.commit()
    flash(f'Checked {ch.name}: {ch.status}')
    return redirect(url_for('index'))

@app.route('/check_all', methods=['POST'])
def check_all():
    urls = [(c.id,c.url) for c in Channel.query.all()]
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    results = loop.run_until_complete(checkers.check_many([u for _,u in urls]))
    # results is list of dicts in same order as URLs
    for i,res in enumerate(results):
        ch_id = urls[i][0]
        ch = Channel.query.get(ch_id)
        ch.status = 'ok' if res['ok'] else 'bad'
        ch.last_checked = datetime.utcnow()
        ch.last_error = res.get('error') or ''
    db.session.commit()
    flash('Checked all channels')
    return redirect(url_for('index'))

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=True)
EOF

cat > models.py <<'EOF'
from flask_sqlalchemy import SQLAlchemy
from datetime import datetime

db = SQLAlchemy()

class Channel(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255))
    country = db.Column(db.String(100))
    category = db.Column(db.String(100))
    url = db.Column(db.Text, unique=False, nullable=False)
    status = db.Column(db.String(20), default='unknown')
    last_checked = db.Column(db.DateTime, nullable=True)
    last_error = db.Column(db.Text, nullable=True)

    def __repr__(self):
        return f'<Channel {self.id} {self.name}>'
EOF

cat > checkers.py <<'EOF'
import asyncio
import aiohttp
import m3u8
from urllib.parse import urljoin
import os
import subprocess

MAX_CONCURRENT = int(os.environ.get('CHECK_CONCURRENCY','20'))
TIMEOUT = int(os.environ.get('CHECK_TIMEOUT','8'))
ENABLE_FFTEST = os.environ.get('ENABLE_FFTEST','1') == '1'
ENABLE_STREAMLINK = os.environ.get('ENABLE_STREAMLINK','1') == '1'

async def check_url(session, url):
    try:
        async with session.head(url, timeout=TIMEOUT, allow_redirects=True) as r:
            status = r.status
            ct = r.headers.get('content-type','')
            return {'status': status, 'content-type': ct}
    except Exception:
        # fallback to GET
        try:
            async with session.get(url, timeout=TIMEOUT, allow_redirects=True) as r:
                status = r.status
                ct = r.headers.get('content-type','')
                text = await r.text()
                return {'status': status, 'content-type': ct, 'text': text}
        except Exception as e:
            return {'error': str(e)}

async def check_url_full(url):
    sem = asyncio.Semaphore(MAX_CONCURRENT)
    async with aiohttp.ClientSession() as session:
        async with sem:
            res = await check_url(session, url)
            ok = False
            err = None
            if res.get('error'):
                err = res['error']
            else:
                ct = res.get('content-type','')
                text = res.get('text','')
                if url.endswith('.m3u8') or 'mpegurl' in ct or 'application/vnd.apple.mpegurl' in ct:
                    # try to parse playlist
                    if not text:
                        try:
                            async with session.get(url, timeout=TIMEOUT) as r:
                                text = await r.text()
                        except Exception as e:
                            err = str(e)
                    try:
                        pl = m3u8.loads(text)
                        if pl.segments:
                            # fetch up to 2 segments
                            seg_ok = 0
                            for seg in pl.segments[:2]:
                                seg_url = urljoin(url, seg.uri)
                                try:
                                    async with session.get(seg_url, timeout=TIMEOUT) as rs:
                                        if rs.status == 200:
                                            seg_ok +=1
                                except Exception:
                                    pass
                            ok = seg_ok>0
                        else:
                            ok = False
                    except Exception as e:
                        err = str(e)
                else:
                    ok = res.get('status') and 200 <= res['status'] < 400
            # optionally run ffmpeg or streamlink for a short playback test
            if not ok and ENABLE_FFTEST:
                try:
                    p = subprocess.run(['ffmpeg','-t','5','-i',url,'-f','null','-'], capture_output=True, timeout=20)
                    if p.returncode == 0:
                        ok = True
                except Exception:
                    pass
            if not ok and ENABLE_STREAMLINK:
                try:
                    p = subprocess.run(['streamlink','--stream-url',url,'best'], capture_output=True, timeout=15)
                    if p.returncode == 0 and p.stdout:
                        ok = True
                except Exception:
                    pass
            return {'ok': ok, 'error': err}

async def check_many(urls):
    sem = asyncio.Semaphore(MAX_CONCURRENT)
    async with aiohttp.ClientSession() as session:
        async def _chk(u):
            async with sem:
                return await check_url_full(u)
        tasks = [asyncio.create_task(_chk(u)) for u in urls]
        return await asyncio.gather(*tasks)
EOF

cat > requirements.txt <<'EOF'
Flask>=2.0
flask_sqlalchemy
aiohttp
m3u8
python-dotenv
EOF

cat > templates/index.html <<'EOF'
<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/css/bootstrap.min.css" rel="stylesheet">
  <title>M3U Manager</title>
</head>
<body class="p-4">
<div class="container">
  <h1>M3U Manager</h1>
  <div class="mb-3">
    <a class="btn btn-primary" href="/add">Add</a>
    <a class="btn btn-secondary" href="/import">Import M3U</a>
    <form style="display:inline" method="post" action="/check_all"><button class="btn btn-warning">Check all</button></form>
    <a class="btn btn-success" href="/export">Export M3U</a>
  </div>
  {% with messages = get_flashed_messages() %}
    {% if messages %}
      <div class="alert alert-info">{% for m in messages %}{{m}}<br>{% endfor %}</div>
    {% endif %}
  {% endwith %}
  <table class="table table-sm">
    <thead><tr><th>ID</th><th>Name</th><th>URL</th><th>Status</th><th>Last Checked</th><th>Actions</th></tr></thead>
    <tbody>
    {% for c in channels %}
      <tr>
        <td>{{c.id}}</td>
        <td>{{c.name}}</td>
        <td style="max-width:400px; overflow:hidden; text-overflow:ellipsis">{{c.url}}</td>
        <td>{{c.status}}</td>
        <td>{{c.last_checked}}</td>
        <td>
          <a class="btn btn-sm btn-info" href="/edit/{{c.id}}">Edit</a>
          <form style="display:inline" method="post" action="/delete/{{c.id}}"><button class="btn btn-sm btn-danger">Delete</button></form>
          <form style="display:inline" method="post" action="/check/{{c.id}}"><button class="btn btn-sm btn-warning">Check</button></form>
        </td>
      </tr>
    {% endfor %}
    </tbody>
  </table>
</div>
</body>
</html>
EOF

cat > templates/edit.html <<'EOF'
<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/css/bootstrap.min.css" rel="stylesheet">
  <title>Edit Channel</title>
</head>
<body class="p-4">
<div class="container">
  <h1>{{ 'Edit' if channel else 'Add' }} Channel</h1>
  <form method="post">
    <div class="mb-3"><label class="form-label">Name</label><input class="form-control" name="name" value="{{channel.name if channel else ''}}"></div>
    <div class="mb-3"><label class="form-label">Country</label><input class="form-control" name="country" value="{{channel.country if channel else ''}}"></div>
    <div class="mb-3"><label class="form-label">Category</label><input class="form-control" name="category" value="{{channel.category if channel else ''}}"></div>
    <div class="mb-3"><label class="form-label">URL</label><input class="form-control" name="url" value="{{channel.url if channel else ''}}"></div>
    <button class="btn btn-primary">Save</button>
    <a class="btn btn-secondary" href="/">Cancel</a>
  </form>
</div>
</body>
</html>
EOF

cat > templates/import.html <<'EOF'
<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/css/bootstrap.min.css" rel="stylesheet">
  <title>Import M3U</title>
</head>
<body class="p-4">
<div class="container">
  <h1>Import M3U</h1>
  <form method="post" enctype="multipart/form-data">
    <div class="mb-3"><input type="file" name="file" class="form-control"></div>
    <button class="btn btn-primary">Upload</button>
    <a class="btn btn-secondary" href="/">Back</a>
  </form>
</div>
</body>
</html>
EOF

cat > Dockerfile <<'EOF'
FROM python:3.11-slim
WORKDIR /app
COPY . /app
RUN pip install --no-cache-dir -r requirements.txt
EXPOSE 5000
CMD ["python","app.py"]
EOF

cat > README.md <<'EOF'
# Flask M3U Manager

Simple Flask app to manage M3U/M3U8 lists, import/export and check stream availability.

Requirements:
- Python 3.10+
- ffmpeg (optional, used for playback checks)
- streamlink (optional)

Run locally:
- python -m venv venv
- source venv/bin/activate
- pip install -r requirements.txt
- python app.py

Configuration via environment variables:
- ENABLE_FFTEST (1/0) default 1
- ENABLE_STREAMLINK (1/0) default 1
- CHECK_CONCURRENCY default 20
- CHECK_TIMEOUT default 8

Notes:
- Default config enables ffmpeg/streamlink tests as requested. Ensure ffmpeg and streamlink are installed on the host/container if you want playback checks.
- For many URLs set CHECK_CONCURRENCY lower if encountering connection limits.
EOF

cat > .github/workflows/ci.yml <<'EOF'
name: CI
on: [push]
jobs:
  lint:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: Set up Python
        uses: actions/setup-python@v4
        with:
          python-version: '3.11'
      - name: Install deps
        run: pip install -r requirements.txt
      - name: Run flake8
        run: |
          pip install flake8 || true
          flake8 || true
EOF

# add files to git
git add .

# commit only if there are changes
if git diff --cached --quiet; then
  echo "No changes to commit."
else
  git commit -m "$COMMIT_MSG"
fi

# push branch
echo "Pushing branch '$BRANCH' to origin..."
git push -u origin "$BRANCH"

echo "Done. Branch '$BRANCH' pushed. You can open a PR on GitHub from this branch."
EOF