from flask import Flask, render_template, request, redirect, url_for, flash, jsonify, session
from flask_login import LoginManager, login_user, logout_user, login_required, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from database import db, User, Election, Candidate, Vote, VoteReceipt
from datetime import datetime, timedelta
from flask_mail import Mail, Message
import hashlib
import json
import secrets
import re

app = Flask(__name__)
app.config['SECRET_KEY'] = 'your-secret-key-change-this-in-production'
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///voting.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

# Email configuration (Update with your email settings)
app.config['MAIL_SERVER'] = 'smtp.gmail.com'
app.config['MAIL_PORT'] = 587
app.config['MAIL_USE_TLS'] = True
app.config['MAIL_USE_SSL'] = False
app.config['MAIL_USERNAME'] = 'your-email@gmail.com'  # Update this
app.config['MAIL_PASSWORD'] = 'your-app-password'  # Update this (use App Password for Gmail)
app.config['MAIL_DEFAULT_SENDER'] = 'noreply@electrovote.com'

db.init_app(app)
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'login'
mail = Mail(app)

# Make datetime available to all templates
@app.context_processor
def inject_datetime():
    return {
        'datetime': datetime,
        'timedelta': timedelta
    }

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

# Helper function to send email
def send_email(recipient, subject, body, html_body=None):
    try:
        msg = Message(subject, recipients=[recipient])
        msg.body = body
        if html_body:
            msg.html = html_body
        mail.send(msg)
        return True
    except Exception as e:
        print(f"Email error: {e}")
        return False

# Helper function to generate vote receipt
def generate_vote_receipt(vote_id, user_id, candidate_id, election_id, timestamp):
    vote_data = {
        'vote_id': vote_id,
        'user_id': hashlib.sha256(str(user_id).encode()).hexdigest()[:16],
        'candidate_id': candidate_id,
        'election_id': election_id,
        'timestamp': timestamp.isoformat()
    }
    receipt_hash = hashlib.sha256(json.dumps(vote_data).encode()).hexdigest()
    return receipt_hash

# Initialize database and create default admin
with app.app_context():
    db.create_all()
    if not User.query.filter_by(role='admin').first():
        admin = User(
            student_id='ADMIN001',
            name='System Administrator',
            email='admin@electrovote.com',
            password=generate_password_hash('admin123'),
            role='admin'
        )
        db.session.add(admin)
        db.session.commit()
        print("Default admin created: Student ID='ADMIN001', Password='admin123'")

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        student_id = request.form['student_id']
        password = request.form['password']
        user = User.query.filter_by(student_id=student_id).first()
        
        if user and check_password_hash(user.password, password):
            login_user(user)
            if user.role == 'admin':
                return redirect(url_for('admin_dashboard'))
            else:
                return redirect(url_for('student_dashboard'))
        else:
            flash('Invalid Student ID or Password', 'error')
    return render_template('login.html')

@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('index'))

# Student Routes
@app.route('/student/dashboard')
@login_required
def student_dashboard():
    if current_user.role != 'student':
        return redirect(url_for('admin_dashboard'))
    
    now = datetime.utcnow()
    
    # Get active elections
    active_elections = Election.query.filter(
        Election.start_date <= now,
        Election.end_date >= now,
        Election.is_active == True
    ).all()
    
    # Get upcoming elections
    upcoming_elections = Election.query.filter(
        Election.start_date > now,
        Election.is_active == True
    ).all()
    
    return render_template('student_dashboard.html', 
                         elections=active_elections, 
                         upcoming_elections=upcoming_elections,
                         user=current_user)

@app.route('/student/profile', methods=['GET', 'POST'])
@login_required
def student_profile():
    if current_user.role != 'student':
        return redirect(url_for('admin_dashboard'))
    
    if request.method == 'POST':
        # Update profile
        name = request.form.get('name')
        email = request.form.get('email')
        department = request.form.get('department')
        year_of_study = request.form.get('year_of_study')
        
        if name:
            current_user.name = name
        if email:
            current_user.email = email
        if department:
            current_user.department = department
        if year_of_study:
            current_user.year_of_study = int(year_of_study)
        
        db.session.commit()
        flash('Profile updated successfully!', 'success')
        return redirect(url_for('student_profile'))
    
    # Get voting history
    votes = Vote.query.filter_by(user_id=current_user.id).all()
    voting_history = []
    for vote in votes:
        election = Election.query.get(vote.election_id)
        candidate = Candidate.query.get(vote.candidate_id)
        voting_history.append({
            'election': election,
            'candidate': candidate,
            'timestamp': vote.timestamp
        })
    
    return render_template('student_profile.html', user=current_user, voting_history=voting_history)

@app.route('/student/change_password', methods=['POST'])
@login_required
def change_password():
    if current_user.role != 'student':
        return jsonify({'error': 'Unauthorized'}), 403
    
    current_password = request.json.get('current_password')
    new_password = request.json.get('new_password')
    
    if not check_password_hash(current_user.password, current_password):
        return jsonify({'error': 'Current password is incorrect'}), 400
    
    if len(new_password) < 4:
        return jsonify({'error': 'Password must be at least 4 characters'}), 400
    
    current_user.password = generate_password_hash(new_password)
    db.session.commit()
    
    return jsonify({'success': True, 'message': 'Password changed successfully'})

@app.route('/vote/<int:election_id>')
@login_required
def vote_page(election_id):
    if current_user.role != 'student':
        return redirect(url_for('admin_dashboard'))
    
    if current_user.has_voted:
        flash('You have already cast your vote!', 'error')
        return redirect(url_for('student_dashboard'))
    
    election = Election.query.get_or_404(election_id)
    now = datetime.utcnow()
    
    if not (election.start_date <= now <= election.end_date):
        flash('This election is not active', 'error')
        return redirect(url_for('student_dashboard'))
    
    candidates = Candidate.query.filter_by(election_id=election_id).all()
    return render_template('vote.html', election=election, candidates=candidates)

@app.route('/cast_vote', methods=['POST'])
@login_required
def cast_vote():
    if current_user.role != 'student' or current_user.has_voted:
        return jsonify({'error': 'Already voted'}), 403
    
    data = request.get_json()
    candidate_id = data.get('candidate_id')
    election_id = data.get('election_id')
    
    election = Election.query.get(election_id)
    now = datetime.utcnow()
    
    if not (election.start_date <= now <= election.end_date):
        return jsonify({'error': 'Election not active'}), 400
    
    candidate = Candidate.query.get(candidate_id)
    if not candidate or candidate.election_id != election_id:
        return jsonify({'error': 'Invalid candidate'}), 400
    
    # Record vote
    vote = Vote(user_id=current_user.id, candidate_id=candidate_id, election_id=election_id)
    candidate.vote_count += 1
    current_user.has_voted = True
    
    db.session.add(vote)
    db.session.commit()
    
    # Generate receipt
    receipt_hash = generate_vote_receipt(vote.id, current_user.id, candidate_id, election_id, vote.timestamp)
    receipt = VoteReceipt(vote_id=vote.id, receipt_hash=receipt_hash)
    db.session.add(receipt)
    db.session.commit()
    
    # Send email receipt
    if current_user.email:
        subject = f"ElectroVote - Vote Confirmation for {election.title}"
        body = f"""
Dear {current_user.name},

Thank you for participating in the {election.title} election.

Your vote has been successfully recorded.

Vote Details:
- Election: {election.title}
- Candidate: {candidate.name}
- Date: {vote.timestamp.strftime('%Y-%m-%d %H:%M:%S')}
- Receipt ID: {receipt_hash[:16]}

This is an automated message. Please keep this email for your records.

Best regards,
ElectroVote Team
        """
        html_body = f"""
<!DOCTYPE html>
<html>
<head><style>
    body {{ font-family: Arial, sans-serif; }}
    .container {{ max-width: 600px; margin: 0 auto; padding: 20px; }}
    .header {{ background: linear-gradient(135deg, #2563eb, #3b82f6); color: white; padding: 20px; text-align: center; }}
    .content {{ padding: 20px; background: #f9fafb; }}
    .footer {{ text-align: center; padding: 20px; color: #6b7280; font-size: 12px; }}
</style></head>
<body>
<div class="container">
    <div class="header">
        <h2>✓ Vote Confirmed</h2>
    </div>
    <div class="content">
        <p>Dear <strong>{current_user.name}</strong>,</p>
        <p>Thank you for participating in the <strong>{election.title}</strong> election.</p>
        <h3>Vote Details:</h3>
        <ul>
            <li><strong>Election:</strong> {election.title}</li>
            <li><strong>Candidate:</strong> {candidate.name}</li>
            <li><strong>Date:</strong> {vote.timestamp.strftime('%Y-%m-%d %H:%M:%S')}</li>
            <li><strong>Receipt ID:</strong> <code>{receipt_hash[:16]}</code></li>
        </ul>
        <p>Your vote has been securely recorded and verified.</p>
    </div>
    <div class="footer">
        <p>This is an automated message. Please do not reply to this email.</p>
        <p>&copy; 2024 ElectroVote - Secure University Voting System</p>
    </div>
</div>
</body>
</html>
        """
        send_email(current_user.email, subject, body, html_body)
    
    return jsonify({'success': True, 'message': 'Vote cast successfully!', 'receipt': receipt_hash})

@app.route('/results')
def results():
    elections = Election.query.filter_by().all()
    results_data = []
    
    for election in elections:
        candidates = Candidate.query.filter_by(election_id=election.id).all()
        total_votes = sum(c.vote_count for c in candidates)
        results_data.append({
            'election': election,
            'candidates': candidates,
            'total_votes': total_votes
        })
    
    return render_template('results.html', results_data=results_data)

@app.route('/api/live_results/<int:election_id>')
def live_results(election_id):
    candidates = Candidate.query.filter_by(election_id=election_id).all()
    data = [{'name': c.name, 'party': c.party, 'votes': c.vote_count} for c in candidates]
    return jsonify(data)

# Admin Routes
@app.route('/admin/dashboard')
@login_required
def admin_dashboard():
    if current_user.role != 'admin':
        return redirect(url_for('student_dashboard'))
    
    total_students = User.query.filter_by(role='student').count()
    total_votes_cast = Vote.query.count()
    active_elections = Election.query.filter_by(is_active=True).count()
    total_candidates = Candidate.query.count()
    voted_students = User.query.filter_by(role='student', has_voted=True).count()
    
    stats = {
        'total_students': total_students,
        'total_votes_cast': total_votes_cast,
        'active_elections': active_elections,
        'total_candidates': total_candidates,
        'voted_students': voted_students,
        'turnout_percentage': (voted_students / total_students * 100) if total_students > 0 else 0
    }
    
    elections = Election.query.all()
    students = User.query.filter_by(role='student').order_by(User.created_at.desc()).all()
    
    return render_template('admin_dashboard.html', stats=stats, elections=elections, students=students)

@app.route('/admin/manage_voters')
@login_required
def manage_voters():
    if current_user.role != 'admin':
        return redirect(url_for('student_dashboard'))
    
    students = User.query.filter_by(role='student').order_by(User.created_at.desc()).all()
    return render_template('manage_voters.html', students=students)

@app.route('/admin/register_voter', methods=['POST'])
@login_required
def register_voter():
    if current_user.role != 'admin':
        return jsonify({'error': 'Unauthorized'}), 403
    
    student_id = request.form['student_id']
    name = request.form['name']
    email = request.form.get('email', '')
    department = request.form.get('department', '')
    year_of_study = request.form.get('year_of_study')
    password = request.form['password']
    confirm_password = request.form['confirm_password']
    
    # Validation
    if not student_id or not name or not password:
        flash('All fields are required', 'error')
        return redirect(url_for('manage_voters'))
    
    if password != confirm_password:
        flash('Passwords do not match', 'error')
        return redirect(url_for('manage_voters'))
    
    if len(password) < 4:
        flash('Password must be at least 4 characters', 'error')
        return redirect(url_for('manage_voters'))
    
    # Check if student ID already exists
    existing_user = User.query.filter_by(student_id=student_id).first()
    if existing_user:
        flash(f'Student ID {student_id} already exists', 'error')
        return redirect(url_for('manage_voters'))
    
    # Create new student
    student = User(
        student_id=student_id,
        name=name,
        email=email,
        department=department,
        year_of_study=int(year_of_study) if year_of_study else None,
        password=generate_password_hash(password),
        role='student',
        has_voted=False
    )
    db.session.add(student)
    db.session.commit()
    
    # Send welcome email
    if email:
        subject = "Welcome to ElectroVote - Your Voting Account"
        body = f"""
Dear {name},

Welcome to ElectroVote, the university's electronic voting system!

Your account has been created successfully.

Login Credentials:
- Student ID: {student_id}
- Password: {password}

Please login at: http://localhost:5000/login

For security reasons, we recommend changing your password after your first login.

Best regards,
ElectroVote Team
        """
        html_body = f"""
<!DOCTYPE html>
<html>
<head><style>
    body {{ font-family: Arial, sans-serif; }}
    .container {{ max-width: 600px; margin: 0 auto; padding: 20px; }}
    .header {{ background: linear-gradient(135deg, #2563eb, #3b82f6); color: white; padding: 20px; text-align: center; }}
    .content {{ padding: 20px; background: #f9fafb; }}
    .credentials {{ background: white; padding: 15px; border-radius: 8px; margin: 15px 0; }}
    .footer {{ text-align: center; padding: 20px; color: #6b7280; font-size: 12px; }}
</style></head>
<body>
<div class="container">
    <div class="header">
        <h2>🎓 Welcome to ElectroVote!</h2>
    </div>
    <div class="content">
        <p>Dear <strong>{name}</strong>,</p>
        <p>Welcome to ElectroVote, the university's electronic voting system! Your account has been created successfully.</p>
        
        <div class="credentials">
            <h3>Your Login Credentials:</h3>
            <p><strong>Student ID:</strong> {student_id}</p>
            <p><strong>Password:</strong> {password}</p>
        </div>
        
        <p><a href="http://localhost:5000/login" style="background: #2563eb; color: white; padding: 10px 20px; text-decoration: none; border-radius: 5px;">Login Now</a></p>
        
        <p>For security reasons, we recommend changing your password after your first login.</p>
    </div>
    <div class="footer">
        <p>This is an automated message. Please do not reply to this email.</p>
        <p>&copy; 2024 ElectroVote - Secure University Voting System</p>
    </div>
</div>
</body>
</html>
        """
        send_email(email, subject, body, html_body)
    
    flash(f'Voter {name} (ID: {student_id}) registered successfully!', 'success')
    return redirect(url_for('manage_voters'))

@app.route('/admin/delete_voter/<int:user_id>')
@login_required
def delete_voter(user_id):
    if current_user.role != 'admin':
        return redirect(url_for('student_dashboard'))
    
    student = User.query.get_or_404(user_id)
    if student.role == 'admin':
        flash('Cannot delete admin users', 'error')
        return redirect(url_for('manage_voters'))
    
    if student.has_voted:
        flash('Cannot delete a voter who has already cast their vote', 'error')
        return redirect(url_for('manage_voters'))
    
    db.session.delete(student)
    db.session.commit()
    flash(f'Voter {student.name} has been removed', 'success')
    return redirect(url_for('manage_voters'))

@app.route('/admin/reset_voter_password/<int:user_id>', methods=['POST'])
@login_required
def reset_voter_password(user_id):
    if current_user.role != 'admin':
        return jsonify({'error': 'Unauthorized'}), 403
    
    student = User.query.get_or_404(user_id)
    data = request.get_json()
    new_password = data.get('password')
    
    if len(new_password) < 4:
        return jsonify({'error': 'Password must be at least 4 characters'}), 400
    
    student.password = generate_password_hash(new_password)
    db.session.commit()
    
    # Send password reset email
    if student.email:
        subject = "ElectroVote - Password Reset"
        body = f"""
Dear {student.name},

Your password has been reset by the administrator.

Your new login credentials:
- Student ID: {student.student_id}
- Password: {new_password}

Please login and change your password immediately for security reasons.

Best regards,
ElectroVote Team
        """
        send_email(student.email, subject, body)
    
    return jsonify({'success': True, 'message': 'Password reset successfully'})

@app.route('/admin/manage_candidates')
@login_required
def manage_candidates():
    if current_user.role != 'admin':
        return redirect(url_for('student_dashboard'))
    
    candidates = Candidate.query.all()
    elections = Election.query.all()
    return render_template('manage_candidates.html', candidates=candidates, elections=elections)

@app.route('/admin/add_candidate', methods=['POST'])
@login_required
def add_candidate():
    if current_user.role != 'admin':
        return redirect(url_for('student_dashboard'))
    
    name = request.form['name']
    party = request.form['party']
    description = request.form['description']
    election_id = request.form['election_id']
    
    candidate = Candidate(
        name=name,
        party=party,
        description=description,
        election_id=election_id
    )
    db.session.add(candidate)
    db.session.commit()
    flash('Candidate added successfully!', 'success')
    return redirect(url_for('manage_candidates'))

@app.route('/admin/delete_candidate/<int:candidate_id>')
@login_required
def delete_candidate(candidate_id):
    if current_user.role != 'admin':
        return redirect(url_for('student_dashboard'))
    
    candidate = Candidate.query.get_or_404(candidate_id)
    db.session.delete(candidate)
    db.session.commit()
    flash('Candidate deleted successfully!', 'success')
    return redirect(url_for('manage_candidates'))

@app.route('/admin/manage_elections')
@login_required
def manage_elections():
    if current_user.role != 'admin':
        return redirect(url_for('student_dashboard'))
    
    elections = Election.query.all()
    return render_template('manage_elections.html', elections=elections)

@app.route('/admin/add_election', methods=['POST'])
@login_required
def add_election():
    if current_user.role != 'admin':
        return redirect(url_for('student_dashboard'))
    
    title = request.form['title']
    description = request.form['description']
    start_date_str = request.form['start_date']
    end_date_str = request.form['end_date']
    
    start_date = datetime.strptime(start_date_str, '%Y-%m-%dT%H:%M')
    end_date = datetime.strptime(end_date_str, '%Y-%m-%dT%H:%M')
    
    election = Election(
        title=title,
        description=description,
        start_date=start_date,
        end_date=end_date,
        is_active=True
    )
    
    db.session.add(election)
    db.session.commit()
    
    # Send email notification to all students about new election
    students = User.query.filter_by(role='student').all()
    for student in students:
        if student.email:
            subject = f"New Election: {title}"
            body = f"""
Dear {student.name},

A new election "{title}" has been created.

Description: {description}

Voting Period:
From: {start_date.strftime('%Y-%m-%d %H:%M')}
To: {end_date.strftime('%Y-%m-%d %H:%M')}

Please login to ElectroVote to participate.

Best regards,
ElectroVote Team
            """
            send_email(student.email, subject, body)
    
    flash('Election created successfully!', 'success')
    return redirect(url_for('manage_elections'))

@app.route('/admin/toggle_election/<int:election_id>')
@login_required
def toggle_election(election_id):
    if current_user.role != 'admin':
        return redirect(url_for('student_dashboard'))
    
    election = Election.query.get_or_404(election_id)
    election.is_active = not election.is_active
    db.session.commit()
    
    # Send notification about election status change
    if election.is_active:
        students = User.query.filter_by(role='student').all()
        for student in students:
            if student.email:
                subject = f"Election Now Active: {election.title}"
                body = f"""
Dear {student.name},

The election "{election.title}" is now active and ready for voting!

Voting Period:
From: {election.start_date.strftime('%Y-%m-%d %H:%M')}
To: {election.end_date.strftime('%Y-%m-%d %H:%M')}

Please login to ElectroVote to cast your vote.

Best regards,
ElectroVote Team
                """
                send_email(student.email, subject, body)
    
    flash(f'Election {"activated" if election.is_active else "deactivated"}!', 'success')
    return redirect(url_for('manage_elections'))

@app.route('/debug/elections')
@login_required
def debug_elections():
    if current_user.role != 'admin':
        return redirect(url_for('student_dashboard'))
    
    now = datetime.utcnow()
    elections = Election.query.all()
    
    debug_info = []
    for election in elections:
        debug_info.append({
            'id': election.id,
            'title': election.title,
            'start_date': election.start_date.isoformat(),
            'end_date': election.end_date.isoformat(),
            'is_active': election.is_active,
            'current_time': now.isoformat(),
            'is_visible': election.start_date <= now <= election.end_date and election.is_active
        })
    
    return jsonify(debug_info)

if __name__ == '__main__':
    app.run(debug=True)