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