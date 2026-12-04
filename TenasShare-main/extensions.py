from flask_mail import Mail
from flask_wtf.csrf import CSRFProtect
from flask_socketio import SocketIO

mail = Mail()
csrf = CSRFProtect()
socketio = SocketIO()