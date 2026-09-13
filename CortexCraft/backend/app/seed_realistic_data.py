import asyncio
import os
import sys
from datetime import datetime, timedelta
import random
from bson import ObjectId
import motor.motor_asyncio
from dotenv import load_dotenv

# Ensure app directory is in path
app_dir = os.path.dirname(os.path.abspath(__file__))
if app_dir not in sys.path:
    sys.path.insert(0, app_dir)

load_dotenv(os.path.join(app_dir, ".env"))
from utils.auth import hash_password

MONGO_URL = os.getenv("DATABASE_URL") or os.getenv("MONGODB_URL") or "mongodb://localhost:27017"
DB_NAME = "cortexcraft"

# Test personas
PERSONAS = [
    {
        "name": "Alex Chen",
        "email": "testuser@example.com",
        "password": "TestPassword123!",
        "role": "Fullstack Developer & Student",
        "avatar": "https://api.dicebear.com/7.x/avataaars/svg?seed=AlexChen"
    },
    {
        "name": "Priya Sharma",
        "email": "priya.topper@example.com",
        "password": "TestPassword123!",
        "role": "Class Topper / Pro Learner",
        "avatar": "https://api.dicebear.com/7.x/avataaars/svg?seed=PriyaSharma"
    },
    {
        "name": "Aarav Patel",
        "email": "aarav.student@example.com",
        "password": "TestPassword123!",
        "role": "Undergraduate CS Student",
        "avatar": "https://api.dicebear.com/7.x/avataaars/svg?seed=AaravPatel"
    },
    {
        "name": "Jordan Lee",
        "email": "jordan.novice@example.com",
        "password": "TestPassword123!",
        "role": "Novice / High School Learner",
        "avatar": "https://api.dicebear.com/7.x/avataaars/svg?seed=JordanLee"
    },
    {
        "name": "Sarah Jenkins",
        "email": "dev.mentor@example.com",
        "password": "TestPassword123!",
        "role": "Senior Engineering Mentor",
        "avatar": "https://api.dicebear.com/7.x/avataaars/svg?seed=SarahJenkins"
    }
]

QUIZ_TOPICS = [
    {
        "topic": "Data Structures: Trees & Graphs",
        "weak_pool": ["Dijkstra's Algorithm", "AVL Rotations", "Topological Sort", "Red-Black Trees"]
    },
    {
        "topic": "Python: AsyncIO & Concurrency",
        "weak_pool": ["Event Loop Blocking", "Task Cancellation", "asyncio.gather vs wait", "Threadpool Concurrency"]
    },
    {
        "topic": "React 19: Hooks & Performance",
        "weak_pool": ["useMemo Stale Closures", "React 19 Actions", "Concurrent Mode Rendering", "Custom Hooks Error Boundaries"]
    },
    {
        "topic": "System Design & Distributed Systems",
        "weak_pool": ["CAP Theorem Edge Cases", "Consistent Hashing", "Rate Limiting Algorithms", "Database Sharding"]
    },
    {
        "topic": "High School Physics: Classical Mechanics",
        "weak_pool": ["Rotational Dynamics", "Conservation of Angular Momentum", "Simple Harmonic Motion", "Friction Vectors"]
    },
    {
        "topic": "Calculus: Derivatives & Integrals",
        "weak_pool": ["Integration by Parts", "L'Hôpital's Rule", "Chain Rule Multi-Variable", "Taylor Series Expansion"]
    }
]

SERVER_DEFINITIONS = [
    {
        "name": "Cortex Dev Guild",
        "initials": "CDG",
        "isActive": True,
        "channels": [
            "general-dev",
            "fullstack-questions",
            "system-design",
            "code-showcase"
        ]
    },
    {
        "name": "Class Toppers & Exam Prep",
        "initials": "CTE",
        "isActive": False,
        "channels": [
            "study-strategies",
            "maths-and-calculus",
            "physics-marathon",
            "doubt-clearing"
        ]
    },
    {
        "name": "AI Builders & Researchers",
        "initials": "AIR",
        "isActive": False,
        "channels": [
            "groq-and-llms",
            "rag-and-agents",
            "research-papers"
        ]
    }
]

CHAT_SCRIPTS = [
    ("Alex Chen", "Hey everyone! Has anyone tried building custom tools for AI agents using FastAPI?"),
    ("Sarah Jenkins", "Yes! You can define Pydantic schemas for the tool arguments, which serialize cleanly into OpenAI or Groq function definitions."),
    ("Aarav Patel", "That's awesome! I had trouble with async route handlers blocking the event loop when running heavy ML models."),
    ("Sarah Jenkins", "For CPU-bound tasks like ML inference, always offload to a threadpool via `run_in_threadpool` or a worker queue like Celery or RQ."),
    ("Priya Sharma", "Also make sure you profile your database queries. Motor with MongoDB makes async I/O super fast if indexes are set."),
    ("Jordan Lee", "Quick question guys: what is the difference between BFS and DFS when finding the shortest path in unweighted graphs?"),
    ("Priya Sharma", "BFS explores level by level, so the first time you reach your target node, it's guaranteed to be the shortest path! DFS explores depth first and doesn't guarantee the shortest path without checking all routes."),
    ("Jordan Lee", "Thank you Priya, that clears it right up!"),
    ("Alex Chen", "Just pushed our updated study planner using linear regression to budget weekly study hours."),
    ("Aarav Patel", "Going to test the Quiz mode right now on Operating Systems and Concurrency!")
]

async def seed():
    print(f"Connecting to MongoDB Atlas at: {MONGO_URL[:30]}...")
    client = motor.motor_asyncio.AsyncIOMotorClient(MONGO_URL)
    db = client[DB_NAME]

    # 1. Upsert / Seed Personas
    user_map = {}
    print("\n--- Seeding User Personas ---")
    for persona in PERSONAS:
        existing = await db["users"].find_one({"email": persona["email"]})
        hashed = hash_password(persona["password"])
        if existing:
            await db["users"].update_one(
                {"_id": existing["_id"]},
                {"$set": {
                    "name": persona["name"],
                    "password_hash": hashed,
                    "avatar": persona["avatar"],
                    "role": persona["role"]
                }}
            )
            user_id = str(existing["_id"])
            print(f"Updated user: {persona['name']} ({persona['email']}) -> ID: {user_id}")
        else:
            doc = {
                "name": persona["name"],
                "email": persona["email"],
                "password_hash": hashed,
                "avatar": persona["avatar"],
                "role": persona["role"],
                "created_at": datetime.utcnow() - timedelta(days=45)
            }
            res = await db["users"].insert_one(doc)
            user_id = str(res.inserted_id)
            print(f"Created user: {persona['name']} ({persona['email']}) -> ID: {user_id}")
        
        user_map[persona["email"]] = {
            "id": user_id,
            "name": persona["name"],
            "role": persona["role"]
        }

    # 2. Seed Rich Quiz Performance History
    print("\n--- Seeding Realistic Quiz History for Personas ---")
    # Clean previous quiz_results for these test personas
    test_user_ids = [u["id"] for u in user_map.values()]
    await db["quiz_results"].delete_many({"user_id": {"$in": test_user_ids}})

    # Seed data per persona
    # Priya: High performer (80-100% scores)
    priya_id = user_map["priya.topper@example.com"]["id"]
    for i in range(12):
        topic_info = QUIZ_TOPICS[i % len(QUIZ_TOPICS)]
        total_q = random.choice([5, 10])
        score = random.randint(int(total_q * 0.8), total_q)
        incorrect = random.sample(topic_info["weak_pool"], k=max(0, total_q - score))
        timestamp = datetime.utcnow() - timedelta(days=28 - (i * 2), hours=random.randint(1, 12))
        await db["quiz_results"].insert_one({
            "user_id": priya_id,
            "topic": topic_info["topic"],
            "score": score,
            "total_questions": total_q,
            "level": "hard" if i > 6 else "medium",
            "incorrect_topics": incorrect,
            "timestamp": timestamp
        })
    print(f"Seeded 12 high-score quizzes for Priya Sharma (Topper)")

    # Aarav: Intermediate performer (50-75% scores)
    aarav_id = user_map["aarav.student@example.com"]["id"]
    for i in range(10):
        topic_info = QUIZ_TOPICS[i % len(QUIZ_TOPICS)]
        total_q = random.choice([5, 10])
        score = random.randint(int(total_q * 0.5), int(total_q * 0.75))
        incorrect = random.sample(topic_info["weak_pool"], k=min(len(topic_info["weak_pool"]), total_q - score))
        timestamp = datetime.utcnow() - timedelta(days=25 - (i * 2), hours=random.randint(2, 14))
        await db["quiz_results"].insert_one({
            "user_id": aarav_id,
            "topic": topic_info["topic"],
            "score": score,
            "total_questions": total_q,
            "level": "medium",
            "incorrect_topics": incorrect,
            "timestamp": timestamp
        })
    print(f"Seeded 10 intermediate quizzes for Aarav Patel")

    # Jordan: Novice performer (20-40% scores)
    jordan_id = user_map["jordan.novice@example.com"]["id"]
    for i in range(6):
        topic_info = QUIZ_TOPICS[i % len(QUIZ_TOPICS)]
        total_q = 5
        score = random.randint(1, 2)
        incorrect = random.sample(topic_info["weak_pool"], k=total_q - score)
        timestamp = datetime.utcnow() - timedelta(days=15 - (i * 2), hours=random.randint(1, 8))
        await db["quiz_results"].insert_one({
            "user_id": jordan_id,
            "topic": topic_info["topic"],
            "score": score,
            "total_questions": total_q,
            "level": "easy",
            "incorrect_topics": incorrect,
            "timestamp": timestamp
        })
    print(f"Seeded 6 novice quizzes for Jordan Lee")

    # Alex Chen (Primary test account): 14 comprehensive quizzes across all topics with upward progression
    alex_id = user_map["testuser@example.com"]["id"]
    for i in range(14):
        topic_info = QUIZ_TOPICS[i % len(QUIZ_TOPICS)]
        total_q = random.choice([5, 10])
        ratio = 0.6 + (i * 0.025)
        score = min(total_q, max(2, int(total_q * ratio)))
        incorrect = random.sample(topic_info["weak_pool"], k=max(0, total_q - score))
        timestamp = datetime.utcnow() - timedelta(days=30 - (i * 2), hours=random.randint(1, 18))
        await db["quiz_results"].insert_one({
            "user_id": alex_id,
            "topic": topic_info["topic"],
            "score": score,
            "total_questions": total_q,
            "level": "medium" if i < 8 else "hard",
            "incorrect_topics": incorrect,
            "timestamp": timestamp
        })
    print(f"Seeded 14 progressive quizzes for Alex Chen (Primary Tester: testuser@example.com)")

    # 3. Seed Community Servers & Channels
    print("\n--- Seeding Community Servers, Channels, and Live Chat ---")
    await db["servers"].delete_many({"name": {"$in": [s["name"] for s in SERVER_DEFINITIONS]}})
    
    for s_def in SERVER_DEFINITIONS:
        s_doc = {
            "name": s_def["name"],
            "initials": s_def["initials"],
            "isActive": s_def["isActive"]
        }
        s_res = await db["servers"].insert_one(s_doc)
        server_id = str(s_res.inserted_id)
        print(f"Created Server: '{s_def['name']}' (ID: {server_id})")

        # Delete any pre-existing channels for this server
        await db["channels"].delete_many({"server_id": server_id})

        first_channel_id = None
        for chan_name in s_def["channels"]:
            chan_doc = {
                "name": chan_name,
                "type": "text",
                "server_id": server_id
            }
            c_res = await db["channels"].insert_one(chan_doc)
            channel_id = str(c_res.inserted_id)
            if not first_channel_id:
                first_channel_id = channel_id
            print(f"  - Channel: #{chan_name} (ID: {channel_id})")

        # Populate realistic chat messages in the first channel of each server
        if first_channel_id:
            await db["messages"].delete_many({"channel_id": first_channel_id})
            for step, (sender_name, msg_text) in enumerate(CHAT_SCRIPTS):
                sender_data = next((p for p in PERSONAS if p["name"] == sender_name), None)
                sender_id = user_map[sender_data["email"]]["id"] if sender_data else f"user_{random.randint(100, 999)}"
                msg_time = datetime.utcnow() - timedelta(hours=len(CHAT_SCRIPTS) - step, minutes=random.randint(2, 30))
                
                await db["messages"].insert_one({
                    "channel_id": first_channel_id,
                    "sender_id": sender_id,
                    "sender_name": sender_name,
                    "content": msg_text,
                    "timestamp": msg_time,
                    "is_system": False
                })
            print(f"  - Seeded {len(CHAT_SCRIPTS)} realistic messages in #{s_def['channels'][0]}")

    print("\n[SUCCESS] Seeding completed successfully!")
    print("---------------------------------------------------------")
    print("Ready-to-use User Credentials:")
    for p in PERSONAS:
        print(f"* Name: {p['name']:15} | Email: {p['email']:26} | Password: {p['password']}")
    print("---------------------------------------------------------")

if __name__ == "__main__":
    asyncio.run(seed())
