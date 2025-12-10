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

@app.before_request
def before_request():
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