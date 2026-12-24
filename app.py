
import os
import re
import uuid
import smtplib
from functools import wraps
from email.message import EmailMessage

import fitz
from dotenv import load_dotenv
from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash
)
from flask_sqlalchemy import SQLAlchemy
from itsdangerous import URLSafeTimedSerializer, SignatureExpired, BadSignature
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from google import genai

load_dotenv()

app = Flask(__name__)

app.config["SECRET_KEY"] = os.getenv("SECRET_KEY", "careermate-secret-key")
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///careermate.db"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["UPLOAD_FOLDER"] = "uploads"
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024

app.config["MAIL_SERVER"] = "smtp.gmail.com"
app.config["MAIL_PORT"] = 587
app.config["MAIL_USE_TLS"] = True
app.config["MAIL_USERNAME"] = os.getenv("MAIL_USERNAME")
app.config["MAIL_PASSWORD"] = os.getenv("MAIL_PASSWORD")
app.config["MAIL_DEFAULT_SENDER"] = os.getenv("MAIL_USERNAME")

db = SQLAlchemy(app)
os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

serializer = URLSafeTimedSerializer(app.config["SECRET_KEY"])


# -------------------- DATABASE MODELS --------------------

class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(150), unique=True, nullable=False)
    password = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default="student")

    domain = db.Column(db.String(120))
    company = db.Column(db.String(150))
    designation = db.Column(db.String(120))
    experience = db.Column(db.String(50))
    linkedin = db.Column(db.String(255))


class Resume(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    filename = db.Column(db.String(255))
    analysis = db.Column(db.Text)
    created_at = db.Column(db.DateTime, server_default=db.func.now())


class MentorshipRequest(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    alumni_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    message = db.Column(db.Text)
    status = db.Column(db.String(20), default="pending")

    student = db.relationship("User", foreign_keys=[student_id])
    alumni = db.relationship("User", foreign_keys=[alumni_id])


class InterviewResult(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    score = db.Column(db.Integer, default=0)
    feedback = db.Column(db.Text)
    created_at = db.Column(db.DateTime, server_default=db.func.now())


class CareerTwin(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    skills = db.Column(db.Text, nullable=False)
    interests = db.Column(db.Text, nullable=False)
    target_role = db.Column(db.String(150), nullable=False)
    weekly_hours = db.Column(db.Integer, default=5)
    readiness_score = db.Column(db.Integer, default=0)
    analysis = db.Column(db.Text)
    simulation = db.Column(db.Text)
    created_at = db.Column(db.DateTime, server_default=db.func.now())


# -------------------- AUTHENTICATION --------------------

def login_required(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        if not session.get("user_id"):
            flash("Please login first.", "error")
            return redirect(url_for("login"))
        return function(*args, **kwargs)
    return wrapper


def role_required(required_role):
    def decorator(function):
        @wraps(function)
        def wrapper(*args, **kwargs):
            if not session.get("user_id"):
                flash("Please login first.", "error")
                return redirect(url_for("login"))

            if session.get("user_role") != required_role:
                flash("You are not authorized to access this page.", "error")
                return redirect(url_for("dashboard"))

            return function(*args, **kwargs)
        return wrapper
    return decorator


def get_current_user():
    return db.session.get(User, session.get("user_id"))


# -------------------- GEMINI HELPER --------------------

def ask_gemini(prompt):
    if not client:
        return "Gemini API key is not configured. Please check your .env file."

    try:
        response = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=prompt
        )

        return response.text or "No response generated."

    except Exception as error:
        print("Gemini Error:", error)
        return "AI service is temporarily unavailable."


def gemini_response_failed(response):
    return (
        not response
        or response.startswith("Gemini API key is not configured")
        or response.startswith("AI service is temporarily unavailable")
        or response == "No response generated."
    )


# -------------------- EMAIL HELPER --------------------

def send_reset_email(user):
    token = serializer.dumps(user.email, salt="password-reset")

    reset_url = url_for(
        "reset_password",
        token=token,
        _external=True
    )

    message = EmailMessage()
    message["Subject"] = "CareerMate AI - Password Reset"
    message["From"] = app.config["MAIL_USERNAME"]
    message["To"] = user.email

    message.set_content(f"""
Hello {user.name},

We received a request to reset your CareerMate AI password.

Click the link below to create a new password:

{reset_url}

This link expires in 30 minutes.

If you did not request a password reset, you can ignore this email.

Regards,
CareerMate AI Team
""")

    with smtplib.SMTP(app.config["MAIL_SERVER"], app.config["MAIL_PORT"]) as server:
        server.starttls()
        server.login(
            app.config["MAIL_USERNAME"],
            app.config["MAIL_PASSWORD"]
        )
        server.send_message(message)


# -------------------- HOME --------------------

@app.route("/")
def home():
    if session.get("user_id"):
        return redirect(url_for("dashboard"))
    return render_template("home.html")


# -------------------- REGISTER --------------------

@app.route("/register", methods=["GET", "POST"])
def register():
    if session.get("user_id"):
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        role = request.form.get("role", "student").lower()

        domain = request.form.get("domain", "").strip()
        company = request.form.get("company", "").strip()
        designation = request.form.get("designation", "").strip()
        experience = request.form.get("experience", "").strip()
        linkedin = request.form.get("linkedin", "").strip()

        if not name or not email or not password:
            flash("Please fill all required fields.", "error")
            return render_template("register.html")

        if role not in ["student", "alumni"]:
            flash("Invalid account type.", "error")
            return render_template("register.html")

        if User.query.filter_by(email=email).first():
            flash("Email already registered.", "error")
            return render_template("register.html")

        if len(password) < 6:
            flash("Password must contain at least 6 characters.", "error")
            return render_template("register.html")

        if role == "alumni":
            if not all([domain, company, designation, experience, linkedin]):
                flash("Please complete all professional details.", "error")
                return render_template("register.html")

            if not re.match(r"^https?://", linkedin):
                flash("Please enter a valid LinkedIn URL.", "error")
                return render_template("register.html")

        user = User(
            name=name,
            email=email,
            password=generate_password_hash(password),
            role=role,
            domain=domain if role == "alumni" else None,
            company=company if role == "alumni" else None,
            designation=designation if role == "alumni" else None,
            experience=experience if role == "alumni" else None,
            linkedin=linkedin if role == "alumni" else None
        )

        db.session.add(user)
        db.session.commit()

        flash("Registration successful. Please login.", "success")
        return redirect(url_for("login"))

    return render_template("register.html")


# -------------------- LOGIN --------------------

@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("user_id"):
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        user = User.query.filter_by(email=email).first()

        if user and check_password_hash(user.password, password):
            session.clear()
            session["user_id"] = user.id
            session["user_name"] = user.name
            session["user_role"] = user.role
            session.permanent = True

            flash("Welcome back!", "success")
            return redirect(url_for("dashboard"))

        flash("Invalid email or password.", "error")

    return render_template("login.html")


# -------------------- FORGOT PASSWORD --------------------

@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if session.get("user_id"):
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        user = User.query.filter_by(email=email).first()

        if user:
            try:
                if not app.config["MAIL_USERNAME"] or not app.config["MAIL_PASSWORD"]:
                    raise ValueError("Gmail configuration is missing.")
                send_reset_email(user)
            except Exception as error:
                print("Password reset email error:", error)

        flash(
            "If an account exists with that email, a password reset link will be sent.",
            "success"
        )
        return redirect(url_for("login"))

    return render_template("forgot_password.html")


# -------------------- RESET PASSWORD --------------------

@app.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    if session.get("user_id"):
        return redirect(url_for("dashboard"))

    try:
        email = serializer.loads(token, salt="password-reset", max_age=1800)
    except SignatureExpired:
        flash("Your reset link has expired. Please request a new one.", "error")
        return redirect(url_for("forgot_password"))
    except BadSignature:
        flash("Invalid password reset link.", "error")
        return redirect(url_for("forgot_password"))

    user = User.query.filter_by(email=email).first()

    if not user:
        flash("Invalid password reset link.", "error")
        return redirect(url_for("forgot_password"))

    if request.method == "POST":
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        if len(password) < 6:
            flash("Password must contain at least 6 characters.", "error")
            return render_template("reset_password.html")

        if password != confirm_password:
            flash("Passwords do not match.", "error")
            return render_template("reset_password.html")

        user.password = generate_password_hash(password)
        db.session.commit()

        flash("Password changed successfully. Please login.", "success")
        return redirect(url_for("login"))

    return render_template("reset_password.html")


# -------------------- DASHBOARD --------------------

@app.route("/dashboard")
@login_required
def dashboard():
    user = get_current_user()

    if not user:
        session.clear()
        return redirect(url_for("login"))

    if user.role == "student":
        resume_count = Resume.query.filter_by(user_id=user.id).count()
        interview_count = InterviewResult.query.filter_by(user_id=user.id).count()

        return render_template(
            "dashboard.html",
            user=user,
            resume_count=resume_count,
            interview_count=interview_count
        )

    pending_count = MentorshipRequest.query.filter_by(
        alumni_id=user.id, status="pending"
    ).count()

    accepted_count = MentorshipRequest.query.filter_by(
        alumni_id=user.id, status="accepted"
    ).count()

    return render_template(
        "dashboard.html",
        user=user,
        pending_count=pending_count,
        accepted_count=accepted_count
    )


# -------------------- RESUME ANALYZER --------------------

@app.route("/resume", methods=["GET", "POST"])
@role_required("student")
def resume():
    user = get_current_user()
    result = None

    if request.method == "POST":
        file = request.files.get("resume")

        if not file or not file.filename:
            flash("Please upload your resume PDF.", "error")
            return redirect(url_for("resume"))

        if not file.filename.lower().endswith(".pdf"):
            flash("Only PDF files are allowed.", "error")
            return redirect(url_for("resume"))

        filename = secure_filename(file.filename)
        unique_filename = f"{uuid.uuid4().hex}_{filename}"
        filepath = os.path.join(app.config["UPLOAD_FOLDER"], unique_filename)
        file.save(filepath)

        try:
            document = fitz.open(filepath)
            resume_text = "\n".join(page.get_text() for page in document)
            document.close()

            if not resume_text.strip():
                flash("Could not extract text from this PDF.", "error")
                return redirect(url_for("resume"))

            prompt = f"""
Analyze this student's resume.

Give:
1. Overall resume feedback
2. Detected technical skills
3. Strengths
4. Missing skills
5. Improvement suggestions
6. ATS improvement tips

Resume:
{resume_text[:12000]}
"""
            result = ask_gemini(prompt)

            if gemini_response_failed(result):
                flash(result, "error")
                return redirect(url_for("resume"))

            record = Resume(
                user_id=user.id,
                filename=unique_filename,
                analysis=result
            )
            db.session.add(record)
            db.session.commit()

        except Exception as error:
            print("Resume error:", error)
            flash("Resume processing failed.", "error")

    history = Resume.query.filter_by(user_id=user.id).order_by(
        Resume.created_at.desc()
    ).all()

    return render_template("resume.html", result=result, history=history)


# -------------------- CAREER ROADMAP --------------------

@app.route("/roadmap", methods=["GET", "POST"])
@role_required("student")
def roadmap():

    roadmaps = {
        "Full Stack Developer": [
            "Learn HTML, CSS and JavaScript fundamentals",
            "Build responsive webpages using Bootstrap",
            "Learn JavaScript DOM manipulation and ES6",
            "Learn Python or Java backend development",
            "Learn Flask or Spring Boot framework",
            "Learn MySQL and database management",
            "Connect frontend with backend APIs",
            "Build a complete Full Stack web application",
            "Learn Git, GitHub and deployment",
            "Prepare for Full Stack Developer interviews"
        ],
        "Python Developer": [
            "Learn Python syntax, variables and data types",
            "Understand conditions, loops and functions",
            "Learn lists, tuples, sets and dictionaries",
            "Understand OOP concepts in Python",
            "Learn file handling and exception handling",
            "Work with libraries such as NumPy and Pandas",
            "Learn Flask or Django framework",
            "Learn SQL and database connectivity",
            "Build Python projects and REST APIs",
            "Practice Python coding interview questions"
        ],
        "Java Developer": [
            "Learn Java syntax, variables and data types",
            "Understand conditions, loops and arrays",
            "Learn strings and string manipulation",
            "Understand OOP concepts in Java",
            "Learn collections framework",
            "Practice exception handling and file handling",
            "Learn Java 8 features and Stream API",
            "Learn JDBC and MySQL connectivity",
            "Build Java applications and projects",
            "Practice Java and DSA interview questions"
        ],
        "Data Analyst": [
            "Learn Excel fundamentals and formulas",
            "Understand statistics and probability basics",
            "Learn SQL queries and database concepts",
            "Practice SQL joins, grouping and subqueries",
            "Learn Python fundamentals",
            "Learn NumPy and Pandas",
            "Learn data visualization using Matplotlib",
            "Learn Power BI or Tableau",
            "Build real-world data analysis projects",
            "Prepare for Data Analyst interviews"
        ],
        "Data Scientist": [
            "Learn Python programming fundamentals",
            "Learn mathematics and statistics basics",
            "Practice NumPy and Pandas",
            "Learn data cleaning and preprocessing",
            "Learn data visualization",
            "Understand machine learning concepts",
            "Practice regression and classification",
            "Learn model evaluation techniques",
            "Build end-to-end machine learning projects",
            "Prepare for Data Science interviews"
        ],
        "AI/ML Engineer": [
            "Learn Python programming fundamentals",
            "Understand linear algebra and probability",
            "Learn NumPy, Pandas and Matplotlib",
            "Understand machine learning algorithms",
            "Practice supervised and unsupervised learning",
            "Learn deep learning fundamentals",
            "Explore TensorFlow or PyTorch",
            "Learn NLP and Large Language Models",
            "Build and deploy AI/ML projects",
            "Prepare for AI/ML engineering interviews"
        ],
        "Frontend Developer": [
            "Learn HTML structure and semantic elements",
            "Learn CSS styling and layouts",
            "Understand Flexbox and CSS Grid",
            "Learn responsive web design",
            "Learn JavaScript fundamentals",
            "Practice DOM manipulation",
            "Understand APIs and asynchronous JavaScript",
            "Learn React fundamentals",
            "Build responsive frontend projects",
            "Prepare for frontend developer interviews"
        ],
        "Backend Developer": [
            "Learn programming fundamentals using Java or Python",
            "Understand functions and OOP concepts",
            "Learn data structures and algorithms",
            "Understand HTTP and REST API concepts",
            "Learn Flask, Django or Spring Boot",
            "Learn SQL and database design",
            "Understand authentication and authorization",
            "Learn Git and GitHub",
            "Build and deploy backend projects",
            "Prepare for backend developer interviews"
        ],
        "Cybersecurity Analyst": [
            "Understand computer networks fundamentals",
            "Learn Linux commands and operating systems",
            "Understand networking protocols",
            "Learn cybersecurity fundamentals",
            "Understand common security threats",
            "Learn basic Python scripting",
            "Explore ethical hacking concepts legally",
            "Practice using security lab environments",
            "Understand security monitoring and reporting",
            "Prepare for cybersecurity interviews"
        ],
        "Cloud Engineer": [
            "Understand computer networking fundamentals",
            "Learn Linux and command-line basics",
            "Understand virtualization concepts",
            "Learn cloud computing fundamentals",
            "Choose AWS, Azure or Google Cloud",
            "Learn cloud storage and compute services",
            "Understand IAM and cloud security",
            "Learn Docker fundamentals",
            "Build and deploy cloud-based projects",
            "Prepare for cloud engineering interviews"
        ]
    }

    selected = "Full Stack Developer"

    if request.method == "POST":
        requested_career = request.form.get("career", "").strip()

        if requested_career in roadmaps:
            selected = requested_career
        else:
            flash("Please select a valid career.", "error")

    return render_template(
        "roadmap.html",
        roadmaps=roadmaps,
        selected=selected
    )


# -------------------- INTERVIEW ARENA --------------------

@app.route("/interview", methods=["GET", "POST"])
@role_required("student")
def interview():
    user = get_current_user()
    result = None

    if request.method == "POST":
        question = request.form.get("question", "").strip()
        answer = request.form.get("answer", "").strip()

        if question and answer:
            prompt = f"""
Evaluate this student's interview answer.

Question: {question}
Student answer: {answer}

Give:
1. Score out of 100
2. What was good
3. What needs improvement
4. Corrected sample answer
5. Interview tips
"""
            result = ask_gemini(prompt)

            if gemini_response_failed(result):
                flash(result, "error")
                result = None
            else:
                score_match = re.search(r"(\d{1,3})\s*/\s*100", result)
                score = int(score_match.group(1)) if score_match else 0
                score = min(score, 100)

                record = InterviewResult(
                    user_id=user.id,
                    score=score,
                    feedback=result
                )
                db.session.add(record)
                db.session.commit()

    history = InterviewResult.query.filter_by(user_id=user.id).order_by(
        InterviewResult.created_at.desc()
    ).all()

    return render_template("interview.html", result=result, history=history)


# -------------------- AI CAREER TWIN --------------------

@app.route("/career-twin", methods=["GET", "POST"])
@role_required("student")
def career_twin():
    user = get_current_user()

    latest = CareerTwin.query.filter_by(
        user_id=user.id
    ).order_by(
        CareerTwin.created_at.desc(),
        CareerTwin.id.desc()
    ).first()

    result = latest.analysis if latest else None
    simulation_result = latest.simulation if latest else None

    if request.method == "POST":

        action = request.form.get("action", "analyze").strip()

        # -------- GENERATE CAREER TWIN --------

        if action == "analyze":

            skills = request.form.get("skills", "").strip()
            interests = request.form.get("interests", "").strip()
            target_role = request.form.get("target_role", "").strip()

            try:
                weekly_hours = int(request.form.get("weekly_hours", 5))
            except (ValueError, TypeError):
                weekly_hours = 5

            weekly_hours = max(1, min(weekly_hours, 60))

            if not skills or not interests or not target_role:
                flash("Please complete all Career Twin fields.", "error")
                return redirect(url_for("career_twin"))

            prompt = f"""
You are CareerMate AI Career Twin, an expert career mentor.

Analyze this student's career profile.

Student name: {user.name}
Current skills: {skills}
Interests: {interests}
Target job role: {target_role}
Available learning time per week: {weekly_hours} hours

Return your answer in this exact structure:

READINESS_SCORE: [integer from 0 to 100]

CAREER PROFILE
Explain the student's current position.

CURRENT STRENGTHS
List the strongest skills and advantages.

SKILL GAPS
List the important missing skills for the target role.

CAREER OPPORTUNITIES
Suggest three realistic entry-level job roles.

PERSONALIZED 30-DAY ACTION PLAN
Give a practical week-by-week plan based on the available hours.

PROJECT RECOMMENDATIONS
Suggest three portfolio projects suitable for this student.

INTERVIEW PREPARATION
List important topics and practice activities.

Be realistic, specific, beginner-friendly and encouraging.
Do not guarantee jobs or salaries.
"""

            result = ask_gemini(prompt)

            if gemini_response_failed(result):
                flash(result, "error")
                return redirect(url_for("career_twin"))

            score_match = re.search(
                r"READINESS_SCORE\s*:\s*(\d{1,3})",
                result,
                re.IGNORECASE
            )

            score = int(score_match.group(1)) if score_match else 0
            score = max(0, min(score, 100))

            twin = CareerTwin(
                user_id=user.id,
                skills=skills,
                interests=interests,
                target_role=target_role,
                weekly_hours=weekly_hours,
                readiness_score=score,
                analysis=result,
                simulation=None
            )

            db.session.add(twin)
            db.session.commit()

            flash("Your new AI Career Twin has been generated!", "success")
            return redirect(url_for("career_twin"))

        # -------- WHAT-IF SIMULATOR --------

        elif action == "simulate":

            scenario = request.form.get("scenario", "").strip()

            twin_id = request.form.get("twin_id", type=int)

            if twin_id:
                selected_twin = CareerTwin.query.filter_by(
                    id=twin_id,
                    user_id=user.id
                ).first()
            else:
                selected_twin = CareerTwin.query.filter_by(
                    user_id=user.id
                ).order_by(
                    CareerTwin.created_at.desc(),
                    CareerTwin.id.desc()
                ).first()

            if not selected_twin:
                flash("Create your Career Twin profile first.", "error")
                return redirect(url_for("career_twin"))

            if not scenario:
                flash("Please enter a career scenario.", "error")
                return redirect(url_for("career_twin"))

            prompt = f"""
You are the What-If Career Simulator inside CareerMate AI.

Student's current profile:
Skills: {selected_twin.skills}
Interests: {selected_twin.interests}
Target role: {selected_twin.target_role}
Weekly learning hours: {selected_twin.weekly_hours}
Current readiness score: {selected_twin.readiness_score}/100

Student's what-if question:
{scenario}

Analyze this scenario.

Give:
1. POSSIBLE OUTCOME
2. NEW SKILLS REQUIRED
3. ADVANTAGES
4. CHALLENGES
5. REALISTIC LEARNING PLAN
6. PROJECT IDEAS
7. YOUR RECOMMENDATION

Compare this scenario with the student's current profile.
Be practical and honest. Do not promise a job or salary.
"""

            simulation_result = ask_gemini(prompt)

            if gemini_response_failed(simulation_result):
                flash(simulation_result, "error")
                return redirect(url_for("career_twin"))

            selected_twin.simulation = simulation_result
            db.session.commit()

            flash("Career simulation completed!", "success")
            return redirect(url_for("career_twin"))

        else:
            flash("Invalid Career Twin action.", "error")
            return redirect(url_for("career_twin"))

    # -------- LOAD LATEST REPORT --------

    latest = CareerTwin.query.filter_by(
        user_id=user.id
    ).order_by(
        CareerTwin.created_at.desc(),
        CareerTwin.id.desc()
    ).first()

    result = latest.analysis if latest else None
    simulation_result = latest.simulation if latest else None

    history = CareerTwin.query.filter_by(
        user_id=user.id
    ).order_by(
        CareerTwin.created_at.desc(),
        CareerTwin.id.desc()
    ).all()

    return render_template(
        "career_twin.html",
        user=user,
        latest=latest,
        result=result,
        simulation_result=simulation_result,
        history=history
    )


# -------------------- ALUMNI CONNECT --------------------

@app.route("/alumni")
@login_required
def alumni():
    user = get_current_user()

    if user.role == "student":
        alumni_list = User.query.filter_by(role="alumni").all()

        requests = MentorshipRequest.query.filter_by(
            student_id=user.id
        ).order_by(MentorshipRequest.id.desc()).all()

        return render_template(
            "alumni.html",
            role="student",
            alumni_list=alumni_list,
            requests=requests
        )

    incoming_requests = MentorshipRequest.query.filter_by(
        alumni_id=user.id
    ).order_by(MentorshipRequest.id.desc()).all()

    return render_template(
        "alumni.html",
        role="alumni",
        incoming_requests=incoming_requests
    )


# -------------------- SEND MENTORSHIP REQUEST --------------------

@app.route("/alumni/send/<int:alumni_id>", methods=["POST"])
@role_required("student")
def send_mentorship(alumni_id):
    student = get_current_user()
    alumni_user = db.session.get(User, alumni_id)

    if not alumni_user or alumni_user.role != "alumni":
        flash("Alumni account not found.", "error")
        return redirect(url_for("alumni"))

    existing = MentorshipRequest.query.filter_by(
        student_id=student.id,
        alumni_id=alumni_id
    ).first()

    if existing:
        flash("You have already sent a request to this alumni.", "error")
        return redirect(url_for("alumni"))

    message = request.form.get("message", "").strip()

    mentorship = MentorshipRequest(
        student_id=student.id,
        alumni_id=alumni_id,
        message=message
    )

    db.session.add(mentorship)
    db.session.commit()

    flash("Mentorship request sent successfully.", "success")
    return redirect(url_for("alumni"))


# -------------------- ACCEPT / REJECT REQUEST --------------------

@app.route("/alumni/manage/<int:request_id>/<action>", methods=["POST"])
@role_required("alumni")
def manage_mentorship(request_id, action):
    alumni_user = get_current_user()

    mentorship = MentorshipRequest.query.filter_by(
        id=request_id,
        alumni_id=alumni_user.id
    ).first_or_404()

    if action not in ["accept", "reject"]:
        flash("Invalid action.", "error")
        return redirect(url_for("alumni"))

    if mentorship.status != "pending":
        flash("This request has already been processed.", "error")
        return redirect(url_for("alumni"))

    mentorship.status = "accepted" if action == "accept" else "rejected"
    db.session.commit()

    flash(f"Request {action}ed successfully.", "success")
    return redirect(url_for("alumni"))


# -------------------- JOB MATCH --------------------

@app.route("/jobs", methods=["GET", "POST"])
@role_required("student")
def jobs():
    result = None

    if request.method == "POST":
        skills = request.form.get("skills", "").strip()
        job = request.form.get("job", "").strip()

        if skills and job:
            prompt = f"""
Analyze job compatibility for a fresher.

Student skills: {skills}
Target job role: {job}

Return:
1. Match score out of 100
2. Matching skills
3. Missing skills
4. Skills to learn next
5. Project suggestions
"""
            ai_result = ask_gemini(prompt)

            result = {
                "score": 0,
                "matched": [],
                "missing": [],
                "analysis": ai_result
            }

            score_match = re.search(
                r"(?:score|match)[^\d]{0,30}(\d{1,3})\s*%?",
                ai_result,
                re.IGNORECASE
            )

            if score_match:
                result["score"] = min(int(score_match.group(1)), 100)

    return render_template("jobs.html", result=result)


# -------------------- PROFILE --------------------

@app.route("/profile")
@login_required
def profile():
    user = get_current_user()

    if not user:
        session.clear()
        return redirect(url_for("login"))

    return render_template("profile.html", user=user)


# -------------------- LOGOUT --------------------

@app.route("/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("login"))


# -------------------- DATABASE INITIALIZATION --------------------

with app.app_context():
    db.create_all()

    columns = [
        ("domain", "VARCHAR(120)"),
        ("company", "VARCHAR(150)"),
        ("designation", "VARCHAR(120)"),
        ("experience", "VARCHAR(50)"),
        ("linkedin", "VARCHAR(255)")
    ]

    existing_columns = [
        column["name"]
        for column in db.session.execute(
            db.text("PRAGMA table_info(user)")
        ).mappings().all()
    ]

    for column_name, column_type in columns:
        if column_name not in existing_columns:
            db.session.execute(
                db.text(
                    f"ALTER TABLE user ADD COLUMN {column_name} {column_type}"
                )
            )

    db.session.commit()


if __name__ == "__main__":
    app.run(debug=True)
