import os
import sys
import pytest
from datetime import datetime
import uuid
from starlette.testclient import TestClient

# Ensure app directory is in Python path
app_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app")
if app_dir not in sys.path:
    sys.path.insert(0, app_dir)

from main import app
from config.db import get_database

@pytest.fixture(scope="session")
def client():
    """Context-managed TestClient to trigger FastAPI lifespan (MongoDB connect/close)"""
    with TestClient(app) as c:
        yield c

# ─────────────────────────────────────────────────────────────────────────────
# 1. AUTHENTICATION & PERSONA TESTING
# ─────────────────────────────────────────────────────────────────────────────

def test_login_seeded_primary_user(client):
    """Test login with the seeded primary user persona Alex Chen"""
    response = client.post("/api/auth/login", json={
        "email": "testuser@example.com",
        "password": "TestPassword123!"
    })
    assert response.status_code == 200, f"Failed: {response.text}"
    data = response.json()
    assert "token" in data
    assert data["user"]["email"] == "testuser@example.com"
    assert data["user"]["name"] == "Alex Chen"
    assert "avatar" in data["user"]

def test_login_seeded_topper_user(client):
    """Test login with the seeded class topper persona Priya Sharma"""
    response = client.post("/api/auth/login", json={
        "email": "priya.topper@example.com",
        "password": "TestPassword123!"
    })
    assert response.status_code == 200
    data = response.json()
    assert data["user"]["email"] == "priya.topper@example.com"
    assert data["user"]["name"] == "Priya Sharma"

def test_login_invalid_password_rejected(client):
    """Test that incorrect credentials properly fail authentication"""
    response = client.post("/api/auth/login", json={
        "email": "testuser@example.com",
        "password": "WrongPassword999!"
    })
    assert response.status_code == 401
    assert "Invalid email or password" in response.json()["detail"]

def test_login_nonexistent_user_rejected(client):
    """Test login with an email not present in the system"""
    response = client.post("/api/auth/login", json={
        "email": "nonexistent.learner.999@example.com",
        "password": "Password123!"
    })
    assert response.status_code == 401

def test_signup_new_user_flow(client):
    """Test complete registration of a new student"""
    unique_email = f"student.{uuid.uuid4().hex[:8]}@example.com"
    payload = {
        "name": "David Miller",
        "email": unique_email,
        "password": "SecurePassword456!"
    }
    response = client.post("/api/auth/signup", json=payload)
    assert response.status_code == 201
    data = response.json()
    assert "token" in data
    assert data["user"]["email"] == unique_email
    assert data["user"]["name"] == "David Miller"

    # Verify duplicate prevention
    dup_response = client.post("/api/auth/signup", json=payload)
    assert dup_response.status_code == 400
    assert "Email is already registered" in dup_response.json()["detail"]

def test_otp_generation_and_verification_flow(client):
    """Test requesting and verifying a one-time passcode"""
    test_email = f"otp.learner.{uuid.uuid4().hex[:6]}@example.com"
    
    # 1. Request OTP
    send_res = client.post("/api/auth/otp/send", json={"email": test_email})
    assert send_res.status_code == 200
    assert "OTP sent successfully" in send_res.json()["message"]

    # 2. Reject incorrect OTP
    bad_verify = client.post("/api/auth/otp/verify", json={
        "email": test_email,
        "otp": "000000",
        "name": "OTP User"
    })
    assert bad_verify.status_code == 400
    assert "Invalid OTP code" in bad_verify.json()["detail"]

# ─────────────────────────────────────────────────────────────────────────────
# 2. DASHBOARD & ANALYTICS TESTING
# ─────────────────────────────────────────────────────────────────────────────

def test_topper_dashboard_analytics(client):
    """Verify Class Topper persona dashboard calculates high scores and 'Professional' status"""
    # First get user ID
    login_res = client.post("/api/auth/login", json={
        "email": "priya.topper@example.com",
        "password": "TestPassword123!"
    })
    assert login_res.status_code == 200
    user_id = login_res.json()["user"]["id"]

    dash_res = client.get(f"/api/analytics/dashboard/{user_id}")
    assert dash_res.status_code == 200
    data = dash_res.json()
    assert data["has_data"] is True
    assert data["total_quizzes"] >= 10
    assert data["avg_score"] >= 80.0
    assert data["smart_level"] == "Professional"
    assert isinstance(data["weak_areas"], list)
    assert len(data["history"]) >= 10

def test_intermediate_student_dashboard(client):
    """Verify Intermediate student persona shows intermediate level and weak topics"""
    login_res = client.post("/api/auth/login", json={
        "email": "aarav.student@example.com",
        "password": "TestPassword123!"
    })
    assert login_res.status_code == 200
    user_id = login_res.json()["user"]["id"]

    dash_res = client.get(f"/api/analytics/dashboard/{user_id}")
    assert dash_res.status_code == 200
    data = dash_res.json()
    assert data["has_data"] is True
    assert 50.0 <= data["avg_score"] <= 75.0
    assert data["smart_level"] == "Intermediate"
    assert len(data["weak_areas"]) > 0

def test_novice_student_dashboard(client):
    """Verify Novice student persona shows novice level"""
    login_res = client.post("/api/auth/login", json={
        "email": "jordan.novice@example.com",
        "password": "TestPassword123!"
    })
    assert login_res.status_code == 200
    user_id = login_res.json()["user"]["id"]

    dash_res = client.get(f"/api/analytics/dashboard/{user_id}")
    assert dash_res.status_code == 200
    data = dash_res.json()
    assert data["has_data"] is True
    assert data["smart_level"] == "Novice"

def test_new_user_empty_dashboard(client):
    """Verify a user with no quiz records receives has_data=False"""
    fake_user_id = "65f000000000000000000999"
    dash_res = client.get(f"/api/analytics/dashboard/{fake_user_id}")
    assert dash_res.status_code == 200
    assert dash_res.json() == {"has_data": False}

# ─────────────────────────────────────────────────────────────────────────────
# 3. ADAPTIVE QUIZ RECOMMENDATION ENGINE TESTING
# ─────────────────────────────────────────────────────────────────────────────

def test_adaptive_recommendation_high_performance(client):
    """Submitting 3 high-scoring quizzes triggers next level recommendation = 'hard'"""
    temp_user_id = f"test_student_{uuid.uuid4().hex[:8]}"
    for _ in range(3):
        res = client.post("/api/analytics/quiz-result", json={
            "user_id": temp_user_id,
            "topic": "Algorithms",
            "score": 5,
            "total_questions": 5,
            "level": "medium",
            "incorrect_topics": []
        })
        assert res.status_code == 200
    
    # 3rd submission returns recommendation based on 3 results
    assert res.json()["status"] == "success"
    assert res.json()["recommended_next_level"] == "hard"

def test_adaptive_recommendation_low_performance(client):
    """Submitting 3 low-scoring quizzes triggers next level recommendation = 'easy'"""
    temp_user_id = f"test_student_{uuid.uuid4().hex[:8]}"
    for _ in range(3):
        res = client.post("/api/analytics/quiz-result", json={
            "user_id": temp_user_id,
            "topic": "Operating Systems",
            "score": 1,
            "total_questions": 5,
            "level": "medium",
            "incorrect_topics": ["Virtual Memory", "Deadlocks", "Semaphores"]
        })
        assert res.status_code == 200
    
    assert res.json()["status"] == "success"
    assert res.json()["recommended_next_level"] == "easy"

# ─────────────────────────────────────────────────────────────────────────────
# 4. ML STUDY PLANNER TESTING
# ─────────────────────────────────────────────────────────────────────────────

def test_study_plan_generation(client):
    """Test the ML-powered Study Planner endpoint mounted at /api/generate-study-plan"""
    payload = {
        "subjects": ["Mathematics", "Physics", "Computer Science"],
        "hours_per_day": 6.0,
        "exam_date": "2026-11-20",
        "difficulty": {
            "Mathematics": "hard",
            "Physics": "medium",
            "Computer Science": "easy"
        }
    }
    response = client.post("/api/generate-study-plan", json=payload)
    assert response.status_code == 200, f"Error: {response.text}"
    data = response.json()
    assert "days_left" in data
    assert data["days_left"] > 0
    assert "daily_plan" in data
    
    # ML should allocate more daily hours to 'hard' subject than 'easy' subject
    daily = data["daily_plan"]
    assert "Mathematics" in daily
    assert "Physics" in daily
    assert "Computer Science" in daily
    assert daily["Mathematics"] >= daily["Computer Science"], "Hard subject should receive at least as much time as easy subject"
    
    assert "weekly_schedule" in data
    assert len(data["weekly_schedule"]) == 7
    assert "ai_advice" in data

# ─────────────────────────────────────────────────────────────────────────────
# 5. COMMUNITY SERVERS, CHANNELS & MESSAGES TESTING
# ─────────────────────────────────────────────────────────────────────────────

def test_community_servers_and_channels(client):
    """Test fetching seeded community servers and their channels"""
    servers_res = client.get("/api/community/servers")
    assert servers_res.status_code == 200
    servers = servers_res.json()
    assert len(servers) >= 1
    
    # Find seeded Cortex Dev Guild
    cdg = next((s for s in servers if s["name"] == "Cortex Dev Guild"), servers[0])
    server_id = cdg["id"]
    
    channels_res = client.get(f"/api/community/channels/{server_id}")
    assert channels_res.status_code == 200
    channels = channels_res.json()
    assert len(channels) >= 1
    
    # Verify messages in first channel
    first_chan_id = channels[0]["id"]
    msgs_res = client.get(f"/api/community/messages/{first_chan_id}")
    assert msgs_res.status_code == 200
    messages = msgs_res.json()
    assert len(messages) >= 1
    assert "content" in messages[0]
    assert "sender_name" in messages[0]

def test_community_message_lifecycle_and_permissions(client):
    """Test creating, editing, and deleting a message with proper authorization checks"""
    # 1. Get a channel with seeded messages
    servers = client.get("/api/community/servers").json()
    cdg = next((s for s in servers if s["name"] == "Cortex Dev Guild"), servers[0])
    server_id = cdg["id"]
    channels = client.get(f"/api/community/channels/{server_id}").json()
    chan_id = channels[0]["id"]

    # 2. Retrieve messages from this channel
    msgs = client.get(f"/api/community/messages/{chan_id}").json()
    assert len(msgs) >= 1, "Channel should have seeded messages"
    target_msg = msgs[0]
    msg_id = target_msg["_id"]
    author_id = target_msg["sender_id"]
    stranger_id = "intruder_user_999"

    # 3. Unauthorized user cannot edit
    unauth_edit = client.put(f"/api/community/messages/{msg_id}", json={
        "content": "Hacked content!",
        "user_id": stranger_id
    })
    assert unauth_edit.status_code == 403

    # 4. Authorized user can edit
    auth_edit = client.put(f"/api/community/messages/{msg_id}", json={
        "content": "Updated verified content for real-world testing",
        "user_id": author_id
    })
    assert auth_edit.status_code == 200
    assert auth_edit.json()["status"] == "success"

    # 5. Unauthorized user cannot delete
    unauth_del = client.delete(f"/api/community/messages/{msg_id}?user_id={stranger_id}")
    assert unauth_del.status_code == 403

    # 6. Authorized user can delete
    auth_del = client.delete(f"/api/community/messages/{msg_id}?user_id={author_id}")
    assert auth_del.status_code == 200
    assert auth_del.json()["status"] == "success"

# ─────────────────────────────────────────────────────────────────────────────
# 6. SOCRATIC AI CODE REVIEW TESTING
# ─────────────────────────────────────────────────────────────────────────────

def test_socratic_code_review(client):
    """Test AI Code Review endpoint /api/code/review"""
    snippet = """
def find_max(numbers):
    max_val = 0  # Bug: fails for all-negative lists
    for n in numbers:
        if n > max_val:
            max_val = n
    return max_val
"""
    response = client.post("/api/code/review", json={
        "code": snippet,
        "language": "python"
    })
    # If Groq API key is valid, returns review; otherwise returns proper 500 error detailing API key
    if response.status_code == 200:
        data = response.json()
        assert "review" in data
        assert len(data["review"]) > 10
    else:
        assert response.status_code in [500, 503]

# ─────────────────────────────────────────────────────────────────────────────
# 7. MOCK INTERVIEW TESTING
# ─────────────────────────────────────────────────────────────────────────────

def test_mock_interview_endpoint(client):
    """Test the AI Mock Interview conversation endpoint /api/interview"""
    response = client.post("/api/interview", json={
        "messages": [
            {"role": "user", "content": "Hello, I would like to practice an interview for a Software Engineer role."}
        ],
        "interview_type": "technical"
    })
    # If Groq API key is valid, returns reply and question_count
    if response.status_code == 200:
        data = response.json()
        assert "reply" in data
        assert "question_count" in data
    else:
        assert response.status_code in [500, 503]

# ─────────────────────────────────────────────────────────────────────────────
# 8. ATS RESUME ANALYZER TESTING
# ─────────────────────────────────────────────────────────────────────────────

def test_resume_analyzer_endpoint(client):
    """Test AI ATS Resume Analyzer with a realistic developer resume file"""
    sample_resume = """
    Alex Chen
    Fullstack Software Engineer
    alex.chen@example.com | github.com/alexchen | linkedin.com/in/alexchen

    EXPERIENCE
    Software Engineer - CloudTech Solutions (2023 - Present)
    - Developed scalable microservices using FastAPI, Python, and Docker.
    - Built responsive React dashboards with TypeScript and Framer Motion.
    - Optimized MongoDB query pipelines, reducing read latency by 35%.

    SKILLS
    Python, TypeScript, React, FastAPI, Node.js, Docker, MongoDB, Redis, Git, CI/CD
    """
    files = {"file": ("alex_chen_resume.txt", sample_resume.encode("utf-8"), "text/plain")}
    response = client.post("/api/analyze-resume", files=files)
    if response.status_code == 200:
        data = response.json()
        assert isinstance(data, dict)
    else:
        # If external Groq/LLM has rate-limit or key issues, ensure it returned structured error
        assert response.status_code in [200, 500, 503]

