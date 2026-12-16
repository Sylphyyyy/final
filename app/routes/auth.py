import hashlib
import secrets
import smtplib
import time
from email.message import EmailMessage

from flask import Blueprint, current_app, render_template, request, redirect, url_for, flash, session
from sqlalchemy import update
from werkzeug.security import check_password_hash, generate_password_hash

from app import db
from app.models import User

auth_bp = Blueprint('auth', __name__)
RESET_TOKEN_TTL_SECONDS = 3600
RESET_REQUEST_COOLDOWN_SECONDS = 60


def _send_password_reset_email(recipient, verification_code):
    config = current_app.config
    if not config['MAIL_SERVER'] or not config['MAIL_DEFAULT_SENDER']:
        current_app.logger.warning(
            'SMTP is not configured; verification code not emailed to %s.',
            recipient,
        )
        return False
    if bool(config['MAIL_USERNAME']) != bool(config['MAIL_PASSWORD']):
        raise RuntimeError('MAIL_USERNAME and MAIL_PASSWORD must both be configured or both omitted.')

    message = EmailMessage()
    message['Subject'] = 'Your ARVEE • AYSCEE password reset code'
    message['From'] = config['MAIL_DEFAULT_SENDER']
    message['To'] = recipient
    message.set_content(
        'A password reset was requested for your account.\n\n'
        f'Your verification code is: {verification_code}\n\n'
        'This code expires in one hour. If you did not request this, ignore this email.'
    )

    if config['MAIL_PORT'] == 465:
        with smtplib.SMTP_SSL(config['MAIL_SERVER'], config['MAIL_PORT'], timeout=20) as smtp:
            if config['MAIL_USERNAME']:
                smtp.login(config['MAIL_USERNAME'], config['MAIL_PASSWORD'])
            smtp.send_message(message)
    else:
        with smtplib.SMTP(config['MAIL_SERVER'], config['MAIL_PORT'], timeout=20) as smtp:
            smtp.starttls()
            if config['MAIL_USERNAME']:
                smtp.login(config['MAIL_USERNAME'], config['MAIL_PASSWORD'])
            smtp.send_message(message)
    return True


@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        user = User.query.filter_by(username=username).first()

        if user and user.check_password(password):
            session['user_id'] = user.id
            session['username'] = user.username
            flash('Logged in successfully.', 'success')
            return redirect(url_for('inventory.index'))

        flash('Invalid username or password.', 'danger')
    return render_template('auth/login.html')


@auth_bp.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        users = User.query.filter(db.func.lower(User.email) == email).limit(2).all()
        if not users:
            configured_admin_email = (current_app.config.get('ADMIN_EMAIL') or '').strip().lower()
            configured_sender_email = (current_app.config.get('MAIL_USERNAME') or '').strip().lower()
            if email and email in {configured_admin_email, configured_sender_email}:
                admin_users = User.query.filter_by(username='admin').limit(2).all()
                if len(admin_users) == 1:
                    admin_user = admin_users[0]
                    admin_user.email = email
                    db.session.commit()
                    users = [admin_user]

        if len(users) == 1:
            user = users[0]
            now = int(time.time())
            last_requested_at = (
                user.reset_token_expires_at - RESET_TOKEN_TTL_SECONDS
                if user.reset_token_expires_at
                else 0
            )
            if now - last_requested_at >= RESET_REQUEST_COOLDOWN_SECONDS:
                verification_code = f'{secrets.randbelow(1000000):06d}'
                user.reset_token_hash = hashlib.sha256(verification_code.encode('utf-8')).hexdigest()
                user.reset_token_expires_at = now + RESET_TOKEN_TTL_SECONDS
                db.session.commit()

                try:
                    sent = _send_password_reset_email(user.email, verification_code)
                except (OSError, smtplib.SMTPException, RuntimeError) as exc:
                    current_app.logger.exception(
                        'Unable to send password reset code to %s; server=%s port=%s username_configured=%s',
                        user.email,
                        current_app.config.get('MAIL_SERVER'),
                        current_app.config.get('MAIL_PORT'),
                        bool(current_app.config.get('MAIL_USERNAME')),
                    )
                    sent = False
                if sent:
                    session['password_reset_email'] = user.email
                    flash('A 6-digit verification code was sent to your email.', 'success')
                    return redirect(url_for('auth.verify_reset_code'))
                flash('We could not send the verification email. Please try again later.', 'danger')
                return render_template('auth/forgot_password.html')

        flash('If an account uses that email, a password reset link has been sent.', 'success')
        return redirect(url_for('auth.login'))

    return render_template('auth/forgot_password.html')


@auth_bp.route('/verify-reset-code', methods=['GET', 'POST'])
def verify_reset_code():
    email = session.get('password_reset_email')
    if not email:
        return redirect(url_for('auth.forgot_password'))

    if request.method == 'POST':
        code = ''.join(filter(str.isdigit, request.form.get('code', '')))
        code_hash = hashlib.sha256(code.encode('utf-8')).hexdigest()
        now = int(time.time())
        user = User.query.filter_by(reset_token_hash=code_hash).filter(db.func.lower(User.email) == email.lower()).first()
        if user and user.reset_token_expires_at and user.reset_token_expires_at > now:
            session['password_reset_verified'] = code_hash
            session.pop('password_reset_email', None)
            return redirect(url_for('auth.reset_password'))
        flash('The verification code is invalid or has expired.', 'danger')

    return render_template('auth/verify_reset_code.html', email=email)


@auth_bp.route('/reset-password', methods=['GET', 'POST'])
@auth_bp.route('/reset-password/<token>', methods=['GET', 'POST'])
def reset_password(token=None):
    token_hash = session.get('password_reset_verified')
    if token:
        token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
    now = int(time.time())
    user = User.query.filter_by(reset_token_hash=token_hash).first()
    if not user or not user.reset_token_expires_at or user.reset_token_expires_at <= now:
        flash('That password reset link is invalid or has expired. Request a new one.', 'danger')
        return redirect(url_for('auth.forgot_password'))

    if request.method == 'POST':
        password = request.form.get('password', '')
        confirmation = request.form.get('confirm_password', '')
        if len(password) < 12 or len(password) > 128:
            flash('Choose a password between 12 and 128 characters.', 'danger')
        elif password != confirmation:
            flash('The passwords do not match.', 'danger')
        else:
            result = db.session.execute(
                update(User)
                .where(
                    User.id == user.id,
                    User.reset_token_hash == token_hash,
                    User.reset_token_expires_at > now,
                )
                .values(
                    password_hash=generate_password_hash(password),
                    reset_token_hash=None,
                    reset_token_expires_at=None,
                )
                .execution_options(synchronize_session=False)
            )
            if result.rowcount != 1:
                db.session.rollback()
                flash('That password reset link is invalid or has expired. Request a new one.', 'danger')
                return redirect(url_for('auth.forgot_password'))
            db.session.commit()
            session.pop('password_reset_verified', None)
            session.pop('password_reset_email', None)
            flash('Your password has been changed. You can now log in.', 'success')
            return redirect(url_for('auth.login'))

    return render_template('auth/reset_password.html')


@auth_bp.route('/logout', methods=['GET', 'POST'])
def logout():
    session.clear()
    flash('You have been logged out.', 'info')
    return redirect(url_for('auth.login'))
