#!/usr/bin/env python3
"""
ClassVault Backend Server
Full REST API with SQLite, file upload/download, JWT-like auth,
enrollment approval, and classroom management.
Run: python3 server.py
"""

import http.server
import json
import sqlite3
import os
import hashlib
import secrets
import time
import re
import mimetypes
import urllib.parse

DB_PATH    = os.path.join(os.path.dirname(__file__), 'db', 'classvault.db')
UPLOAD_DIR = os.path.join(os.path.dirname(__file__), 'uploads')
STATIC_DIR = os.path.dirname(__file__)
PORT = 8080

os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)

SESSIONS = {}  # token -> (user_id, expiry)

# ─── DB ───────────────────────────────────────────────────────────────────────
def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn

def init_db():
    conn = get_db()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            name     TEXT NOT NULL,
            email    TEXT UNIQUE NOT NULL,
            password TEXT NOT NULL,
            role     TEXT NOT NULL CHECK(role IN ('faculty','student')),
            dept     TEXT DEFAULT '',
            created  INTEGER DEFAULT (strftime('%s','now'))
        );

        CREATE TABLE IF NOT EXISTS classrooms (
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            code     TEXT NOT NULL,
            name     TEXT NOT NULL,
            sem      TEXT DEFAULT '',
            section  TEXT DEFAULT 'ALL',
            banner   INTEGER DEFAULT 0,
            owner_id INTEGER REFERENCES users(id),
            created  INTEGER DEFAULT (strftime('%s','now'))
        );

        CREATE TABLE IF NOT EXISTS enrollments (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id   INTEGER REFERENCES users(id),
            classroom_id INTEGER REFERENCES classrooms(id),
            status       TEXT NOT NULL DEFAULT 'pending'
                         CHECK(status IN ('pending','approved','rejected')),
            requested    INTEGER DEFAULT (strftime('%s','now')),
            reviewed     INTEGER,
            UNIQUE(student_id, classroom_id)
        );

        CREATE TABLE IF NOT EXISTS materials (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            classroom_id INTEGER REFERENCES classrooms(id),
            uploader_id  INTEGER REFERENCES users(id),
            filename     TEXT NOT NULL,
            display_name TEXT NOT NULL,
            category     TEXT DEFAULT 'Other',
            description  TEXT DEFAULT '',
            size         INTEGER DEFAULT 0,
            filetype     TEXT DEFAULT 'pdf',
            created      INTEGER DEFAULT (strftime('%s','now'))
        );

        CREATE TABLE IF NOT EXISTS announcements (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            classroom_id INTEGER REFERENCES classrooms(id),
            author_id    INTEGER REFERENCES users(id),
            title        TEXT NOT NULL,
            body         TEXT NOT NULL,
            created      INTEGER DEFAULT (strftime('%s','now'))
        );

        CREATE TABLE IF NOT EXISTS downloads (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id     INTEGER REFERENCES users(id),
            material_id INTEGER REFERENCES materials(id),
            created     INTEGER DEFAULT (strftime('%s','now'))
        );
    """)

    pw_fac = hashlib.sha256(b"faculty123").hexdigest()
    pw_stu = hashlib.sha256(b"student123").hexdigest()
    conn.execute("INSERT OR IGNORE INTO users(name,email,password,role,dept) VALUES(?,?,?,?,?)",
                 ("Dr. Rajesh Kumar","faculty@university.edu",pw_fac,"faculty","Computer Science"))
    conn.execute("INSERT OR IGNORE INTO users(name,email,password,role,dept) VALUES(?,?,?,?,?)",
                 ("Arun Selvam","student@university.edu",pw_stu,"student","CSE"))

    fac = conn.execute("SELECT id FROM users WHERE email='faculty@university.edu'").fetchone()
    fac_id = fac['id']

    classes = [
        ("BECE309L","Artificial Intelligence and Machine Learning","Sem 5","ALL",0),
        ("CS301","Data Structures and Algorithms","Sem 3","A",1),
        ("EC205","Digital Signal Processing","Sem 4","B",2),
        ("MA101","Engineering Mathematics","Sem 1","ALL",3),
    ]
    for c in classes:
        if not conn.execute("SELECT id FROM classrooms WHERE code=?", (c[0],)).fetchone():
            conn.execute("INSERT INTO classrooms(code,name,sem,section,banner,owner_id) VALUES(?,?,?,?,?,?)",
                         (*c, fac_id))

    student = conn.execute("SELECT id FROM users WHERE email='student@university.edu'").fetchone()
    if student:
        for cls in conn.execute("SELECT id FROM classrooms").fetchall():
            conn.execute(
                "INSERT OR IGNORE INTO enrollments(student_id,classroom_id,status,reviewed) VALUES(?,?,'approved',strftime('%s','now'))",
                (student['id'], cls['id'])
            )

    cls1 = conn.execute("SELECT id FROM classrooms WHERE code='BECE309L'").fetchone()
    cls2 = conn.execute("SELECT id FROM classrooms WHERE code='CS301'").fetchone()
    seed_mats = []
    if cls1:
        seed_mats += [
            (cls1['id'],fac_id,"syllabus_bece309l.pdf","BECE309L_AIML_Syllabus.pdf","Syllabus","Complete syllabus with grading criteria",529000,"pdf"),
            (cls1['id'],fac_id,"unit1_intro_ai.pptx","Unit1_Introduction_to_AI.pptx","Lessons","Introduction to AI concepts",2300000,"ppt"),
            (cls1['id'],fac_id,"model_qp_nov2024.pdf","Model_QP_Nov2024.pdf","Model QPs","November 2024 model question paper",1100000,"pdf"),
            (cls1['id'],fac_id,"reference_books.pdf","Reference_Books_List.pdf","References","Reference books for the course",124000,"pdf"),
        ]
    if cls2:
        seed_mats += [
            (cls2['id'],fac_id,"dsa_syllabus.pdf","DSA_Syllabus_2025.pdf","Syllabus","Data Structures syllabus",310000,"pdf"),
            (cls2['id'],fac_id,"sorting_algorithms.pptx","Sorting_Algorithms.pptx","Lessons","Sorting algorithms lesson",3100000,"ppt"),
        ]
    for m in seed_mats:
        if not conn.execute("SELECT id FROM materials WHERE filename=?", (m[2],)).fetchone():
            conn.execute("INSERT INTO materials(classroom_id,uploader_id,filename,display_name,category,description,size,filetype) VALUES(?,?,?,?,?,?,?,?)", m)
            fp = os.path.join(UPLOAD_DIR, m[2])
            if not os.path.exists(fp):
                with open(fp,'wb') as f: f.write(b"Demo file: " + m[3].encode())

    if cls1:
        for title,body in [
            ("Assignment 2 deadline extended","Due to popular request, Assignment 2 deadline extended to Nov 30."),
            ("Extra class on Saturday","Extra class this Saturday at 10 AM covering Unit 4. Mandatory attendance."),
        ]:
            if not conn.execute("SELECT id FROM announcements WHERE title=? AND classroom_id=?",(title,cls1['id'])).fetchone():
                conn.execute("INSERT INTO announcements(classroom_id,author_id,title,body) VALUES(?,?,?,?)",
                             (cls1['id'],fac_id,title,body))

    conn.commit()
    conn.close()
    print("Database initialized")

# ─── Helpers ──────────────────────────────────────────────────────────────────
def json_response(h, data, status=200):
    body = json.dumps(data).encode()
    h.send_response(status)
    h.send_header('Content-Type','application/json')
    h.send_header('Content-Length', len(body))
    h.send_header('Access-Control-Allow-Origin','*')
    h.send_header('Access-Control-Allow-Methods','GET,POST,PUT,DELETE,OPTIONS')
    h.send_header('Access-Control-Allow-Headers','Content-Type,Authorization')
    h.end_headers()
    h.wfile.write(body)

def err(h, msg, status=400):
    json_response(h, {'error': msg}, status)

def get_token(h):
    a = h.headers.get('Authorization','')
    return a[7:] if a.startswith('Bearer ') else None

def get_user(h):
    tok = get_token(h)
    if not tok or tok not in SESSIONS: return None
    uid, exp = SESSIONS[tok]
    if time.time() > exp:
        del SESSIONS[tok]
        return None
    conn = get_db()
    u = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    conn.close()
    return dict(u) if u else None

def require_auth(h, role=None):
    u = get_user(h)
    if not u: err(h,'Unauthorized',401); return None
    if role and u['role'] != role: err(h,'Forbidden',403); return None
    return u

def fmt_size(b):
    if b < 1024: return f"{b} B"
    if b < 1048576: return f"{b//1024} KB"
    return f"{b//1048576} MB"

def guess_type(name):
    ext = name.rsplit('.',1)[-1].lower() if '.' in name else ''
    return {'pdf':'pdf','pptx':'ppt','ppt':'ppt','docx':'doc','doc':'doc',
            'zip':'zip','rar':'zip','mp4':'vid','avi':'vid','mov':'vid'}.get(ext,'pdf')

def fmt_date(ts):
    import datetime
    return datetime.datetime.fromtimestamp(ts).strftime('%Y-%m-%d') if ts else ''

def to_mat(m):
    return {'id':m['id'],'classroomId':m['classroom_id'],'filename':m['filename'],
            'displayName':m['display_name'],'category':m['category'],'description':m['description'],
            'size':fmt_size(m['size']),'filetype':m['filetype'],'date':fmt_date(m['created'])}

def to_cls(c, mats=0, students=0, pending=0, prof=''):
    return {'id':c['id'],'code':c['code'],'name':c['name'],'sem':c['sem'],
            'section':c['section'],'banner':c['banner'],'ownerId':c['owner_id'],
            'materialCount':mats,'studentCount':students,'pendingCount':pending,'prof':prof}

def cls_counts(conn, cid, check_pending=False):
    mats    = conn.execute("SELECT COUNT(*) FROM materials WHERE classroom_id=?",(cid,)).fetchone()[0]
    students= conn.execute("SELECT COUNT(*) FROM enrollments WHERE classroom_id=? AND status='approved'",(cid,)).fetchone()[0]
    pending = conn.execute("SELECT COUNT(*) FROM enrollments WHERE classroom_id=? AND status='pending'",(cid,)).fetchone()[0] if check_pending else 0
    return mats, students, pending

# ─── Handler ──────────────────────────────────────────────────────────────────
class Handler(http.server.BaseHTTPRequestHandler):

    def log_message(self, fmt, *args):
        print(f"  {self.address_string()} {fmt % args}")

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header('Access-Control-Allow-Origin','*')
        self.send_header('Access-Control-Allow-Methods','GET,POST,PUT,DELETE,OPTIONS')
        self.send_header('Access-Control-Allow-Headers','Content-Type,Authorization')
        self.end_headers()

    def do_GET(self):
        p = urllib.parse.urlparse(self.path)
        path, qs = p.path, urllib.parse.parse_qs(p.query)

        if path in ('/','/index.html'):
            return self._serve(os.path.join(STATIC_DIR,'index.html'),'text/html')
        if not path.startswith('/api') and (path.endswith('.css') or path.endswith('.js')):
            ct = 'text/css' if path.endswith('.css') else 'application/javascript'
            return self._serve(os.path.join(STATIC_DIR,path.lstrip('/')), ct)

        if   path == '/api/health':                              json_response(self,{'ok':True})
        elif path == '/api/classrooms':                          self.GET_classrooms()
        elif path == '/api/my/classrooms':                       self.GET_my_classrooms()
        elif path == '/api/my/downloads':                        self.GET_my_downloads()
        elif path == '/api/stats':                               self.GET_stats()
        elif path == '/api/me':                                  self.GET_me()
        elif re.match(r'^/api/classrooms/\d+$',path):           self.GET_classroom(int(path.split('/')[-1]))
        elif re.match(r'^/api/classrooms/\d+/materials$',path): self.GET_materials(int(path.split('/')[-2]),qs)
        elif re.match(r'^/api/classrooms/\d+/announcements$',path): self.GET_announcements(int(path.split('/')[-2]))
        elif re.match(r'^/api/classrooms/\d+/enrollments$',path):   self.GET_enrollments(int(path.split('/')[-2]))
        elif re.match(r'^/api/materials/\d+/download$',path):       self.GET_download(int(path.split('/')[-2]))
        else: err(self,'Not found',404)

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if   path == '/api/auth/login':                              self.POST_login()
        elif path == '/api/auth/register':                           self.POST_register()
        elif path == '/api/auth/logout':                             self.POST_logout()
        elif path == '/api/classrooms':                              self.POST_classroom()
        elif re.match(r'^/api/classrooms/\d+/materials$',path):     self.POST_material(int(path.split('/')[-2]))
        elif re.match(r'^/api/classrooms/\d+/announcements$',path): self.POST_announcement(int(path.split('/')[-2]))
        elif re.match(r'^/api/classrooms/\d+/enroll$',path):        self.POST_enroll(int(path.split('/')[-2]))
        else: err(self,'Not found',404)

    def do_PUT(self):
        path = urllib.parse.urlparse(self.path).path
        if path == '/api/me':
            self.PUT_me()
        elif re.match(r'^/api/enrollments/\d+/(approve|reject)$',path):
            parts = path.split('/')
            self.PUT_enrollment(int(parts[-2]), parts[-1])
        else: err(self,'Not found',404)

    def do_DELETE(self):
        path = urllib.parse.urlparse(self.path).path
        if   re.match(r'^/api/classrooms/\d+$',path):   self.DELETE_classroom(int(path.split('/')[-1]))
        elif re.match(r'^/api/materials/\d+$',path):     self.DELETE_material(int(path.split('/')[-1]))
        elif re.match(r'^/api/announcements/\d+$',path): self.DELETE_announcement(int(path.split('/')[-1]))
        elif re.match(r'^/api/enrollments/\d+$',path):   self.DELETE_enrollment(int(path.split('/')[-1]))
        else: err(self,'Not found',404)

    def _serve(self, fpath, ctype):
        if not os.path.exists(fpath): return err(self,'Not found',404)
        with open(fpath,'rb') as f: data = f.read()
        self.send_response(200)
        self.send_header('Content-Type',ctype)
        self.send_header('Content-Length',len(data))
        self.end_headers()
        self.wfile.write(data)

    def _json(self):
        n = int(self.headers.get('Content-Length',0))
        return json.loads(self.rfile.read(n)) if n else {}

    # ── Auth ───────────────────────────────────────────────────────────────
    def POST_login(self):
        d = self._json()
        email = d.get('email','').strip().lower()
        pw    = d.get('password','')
        if not email or not pw: return err(self,'Email and password required')
        conn = get_db()
        u = conn.execute("SELECT * FROM users WHERE email=? AND password=?",
                         (email, hashlib.sha256(pw.encode()).hexdigest())).fetchone()
        conn.close()
        if not u: return err(self,'Invalid credentials',401)
        tok = secrets.token_hex(32)
        SESSIONS[tok] = (u['id'], time.time()+86400*7)
        json_response(self,{'token':tok,'user':{'id':u['id'],'name':u['name'],'email':u['email'],'role':u['role'],'dept':u['dept']}})

    def POST_register(self):
        d = self._json()
        name  = d.get('name','').strip()
        email = d.get('email','').strip().lower()
        pw    = d.get('password','')
        role  = d.get('role','student')
        dept  = d.get('dept','')
        if not name or not email or not pw: return err(self,'All fields required')
        if role not in ('faculty','student'): return err(self,'Invalid role')
        conn = get_db()
        try:
            cur = conn.execute("INSERT INTO users(name,email,password,role,dept) VALUES(?,?,?,?,?)",
                               (name, email, hashlib.sha256(pw.encode()).hexdigest(), role, dept))
            uid = cur.lastrowid; conn.commit()
        except sqlite3.IntegrityError:
            conn.close(); return err(self,'Email already registered')
        conn.close()
        tok = secrets.token_hex(32)
        SESSIONS[tok] = (uid, time.time()+86400*7)
        json_response(self,{'token':tok,'user':{'id':uid,'name':name,'email':email,'role':role,'dept':dept}},201)

    def POST_logout(self):
        tok = get_token(self)
        if tok and tok in SESSIONS: del SESSIONS[tok]
        json_response(self,{'ok':True})

    def GET_me(self):
        u = require_auth(self)
        if u: json_response(self,{k:u[k] for k in ('id','name','email','role','dept')})

    def PUT_me(self):
        u = require_auth(self)
        if not u: return
        d = self._json()
        name = d.get('name', u['name']).strip()
        dept = d.get('dept', u['dept']).strip()
        conn = get_db()
        conn.execute("UPDATE users SET name=?,dept=? WHERE id=?",(name,dept,u['id']))
        conn.commit(); conn.close()
        json_response(self,{'ok':True,'name':name,'dept':dept})

    # ── Classrooms ─────────────────────────────────────────────────────────
    def GET_classrooms(self):
        conn = get_db()
        rows = conn.execute("SELECT * FROM classrooms ORDER BY created DESC").fetchall()
        result = []
        for c in rows:
            mats, stu, _ = cls_counts(conn, c['id'])
            prof = conn.execute("SELECT name FROM users WHERE id=?",(c['owner_id'],)).fetchone()
            result.append(to_cls(c, mats, stu, 0, prof['name'] if prof else 'Unknown'))
        conn.close(); json_response(self, result)

    def GET_classroom(self, cid):
        conn = get_db()
        c = conn.execute("SELECT * FROM classrooms WHERE id=?",(cid,)).fetchone()
        if not c: conn.close(); return err(self,'Not found',404)
        mats, stu, pend = cls_counts(conn, cid, True)
        prof = conn.execute("SELECT name FROM users WHERE id=?",(c['owner_id'],)).fetchone()
        conn.close()
        json_response(self, to_cls(c, mats, stu, pend, prof['name'] if prof else 'Unknown'))

    def GET_my_classrooms(self):
        u = require_auth(self)
        if not u: return
        conn = get_db()
        if u['role'] == 'faculty':
            rows = conn.execute("SELECT * FROM classrooms WHERE owner_id=? ORDER BY created DESC",(u['id'],)).fetchall()
        else:
            rows = conn.execute("""
                SELECT c.* FROM classrooms c
                JOIN enrollments e ON e.classroom_id=c.id
                WHERE e.student_id=? AND e.status='approved'
                ORDER BY c.created DESC
            """,(u['id'],)).fetchall()
        result = []
        for c in rows:
            mats, stu, pend = cls_counts(conn, c['id'], u['role']=='faculty')
            prof = conn.execute("SELECT name FROM users WHERE id=?",(c['owner_id'],)).fetchone()
            result.append(to_cls(c, mats, stu, pend, prof['name'] if prof else 'Unknown'))
        conn.close(); json_response(self, result)

    def POST_classroom(self):
        u = require_auth(self,'faculty')
        if not u: return
        d = self._json()
        code = d.get('code','').strip().upper()
        name = d.get('name','').strip()
        sem  = d.get('sem','').strip()
        sec  = d.get('section','ALL').strip()
        if not code or not name: return err(self,'Code and name required')
        conn = get_db()
        n = conn.execute("SELECT COUNT(*) FROM classrooms").fetchone()[0]
        cur = conn.execute("INSERT INTO classrooms(code,name,sem,section,banner,owner_id) VALUES(?,?,?,?,?,?)",
                           (code,name,sem,sec,n%6,u['id']))
        cid = cur.lastrowid; conn.commit()
        c = conn.execute("SELECT * FROM classrooms WHERE id=?",(cid,)).fetchone()
        conn.close()
        json_response(self, to_cls(c, 0, 0, 0, u['name']), 201)

    def DELETE_classroom(self, cid):
        u = require_auth(self,'faculty')
        if not u: return
        conn = get_db()
        c = conn.execute("SELECT * FROM classrooms WHERE id=? AND owner_id=?",(cid,u['id'])).fetchone()
        if not c: conn.close(); return err(self,'Not found or not yours',404)
        # Remove files from disk
        for m in conn.execute("SELECT filename FROM materials WHERE classroom_id=?",(cid,)).fetchall():
            fp = os.path.join(UPLOAD_DIR, m['filename'])
            if os.path.exists(fp): os.remove(fp)
        conn.execute("DELETE FROM downloads WHERE material_id IN (SELECT id FROM materials WHERE classroom_id=?)",(cid,))
        conn.execute("DELETE FROM materials WHERE classroom_id=?",(cid,))
        conn.execute("DELETE FROM announcements WHERE classroom_id=?",(cid,))
        conn.execute("DELETE FROM enrollments WHERE classroom_id=?",(cid,))
        conn.execute("DELETE FROM classrooms WHERE id=?",(cid,))
        conn.commit(); conn.close()
        json_response(self,{'ok':True})

    # ── Enrollments ────────────────────────────────────────────────────────
    def POST_enroll(self, cid):
        u = require_auth(self,'student')
        if not u: return
        conn = get_db()
        if not conn.execute("SELECT id FROM classrooms WHERE id=?",(cid,)).fetchone():
            conn.close(); return err(self,'Classroom not found',404)
        existing = conn.execute("SELECT * FROM enrollments WHERE student_id=? AND classroom_id=?",(u['id'],cid)).fetchone()
        if existing:
            conn.close()
            return json_response(self,{'ok':True,'status':existing['status'],'already':True})
        conn.execute("INSERT INTO enrollments(student_id,classroom_id,status) VALUES(?,?,'pending')",(u['id'],cid))
        conn.commit(); conn.close()
        json_response(self,{'ok':True,'status':'pending'},201)

    def GET_enrollments(self, cid):
        u = require_auth(self,'faculty')
        if not u: return
        conn = get_db()
        if not conn.execute("SELECT id FROM classrooms WHERE id=? AND owner_id=?",(cid,u['id'])).fetchone():
            conn.close(); return err(self,'Not found',404)
        rows = conn.execute("""
            SELECT e.id, e.status, e.requested, e.reviewed,
                   us.id as uid, us.name, us.email, us.dept
            FROM enrollments e JOIN users us ON us.id=e.student_id
            WHERE e.classroom_id=?
            ORDER BY CASE e.status WHEN 'pending' THEN 0 WHEN 'approved' THEN 1 ELSE 2 END, e.requested DESC
        """,(cid,)).fetchall()
        conn.close()
        json_response(self,[{
            'id':r['id'],'status':r['status'],
            'requested':fmt_date(r['requested']),
            'reviewed':fmt_date(r['reviewed']) if r['reviewed'] else None,
            'student':{'id':r['uid'],'name':r['name'],'email':r['email'],'dept':r['dept']}
        } for r in rows])

    def PUT_enrollment(self, eid, action):
        u = require_auth(self,'faculty')
        if not u: return
        if action not in ('approve','reject'): return err(self,'Invalid action')
        status = 'approved' if action == 'approve' else 'rejected'
        conn = get_db()
        e = conn.execute("""
            SELECT e.* FROM enrollments e
            JOIN classrooms c ON c.id=e.classroom_id
            WHERE e.id=? AND c.owner_id=?
        """,(eid,u['id'])).fetchone()
        if not e: conn.close(); return err(self,'Not found',404)
        conn.execute("UPDATE enrollments SET status=?,reviewed=strftime('%s','now') WHERE id=?",(status,eid))
        conn.commit(); conn.close()
        json_response(self,{'ok':True,'status':status})

    def DELETE_enrollment(self, eid):
        u = require_auth(self,'faculty')
        if not u: return
        conn = get_db()
        e = conn.execute("""
            SELECT e.* FROM enrollments e
            JOIN classrooms c ON c.id=e.classroom_id
            WHERE e.id=? AND c.owner_id=?
        """,(eid,u['id'])).fetchone()
        if not e: conn.close(); return err(self,'Not found',404)
        conn.execute("DELETE FROM enrollments WHERE id=?",(eid,))
        conn.commit(); conn.close()
        json_response(self,{'ok':True})

    # ── Materials ──────────────────────────────────────────────────────────
    def GET_materials(self, cid, qs):
        cat = qs.get('category',[None])[0]
        conn = get_db()
        q = "SELECT * FROM materials WHERE classroom_id=?"
        args = [cid]
        if cat: q += " AND category=?"; args.append(cat)
        q += " ORDER BY created DESC"
        rows = conn.execute(q,args).fetchall()
        conn.close(); json_response(self,[to_mat(m) for m in rows])

    def POST_material(self, cid):
        u = require_auth(self,'faculty')
        if not u: return
        ct = self.headers.get('Content-Type','')
        if 'multipart/form-data' not in ct: return err(self,'Expected multipart/form-data')
        boundary = ct.split('boundary=')[-1].encode()
        raw = self.rfile.read(int(self.headers.get('Content-Length',0)))
        fields, file_data, file_name = {}, None, None
        for part in raw.split(b'--'+boundary)[1:]:
            if b'\r\n\r\n' not in part: continue
            hdr_raw, body = part.split(b'\r\n\r\n',1)
            body = body.rstrip(b'\r\n')
            hdr = hdr_raw.decode('utf-8',errors='replace')
            disp = {}
            for seg in hdr.split(';'):
                seg = seg.strip()
                if '=' in seg:
                    k,v = seg.split('=',1)
                    disp[k.strip()] = v.strip().strip('"')
            if disp.get('filename'): file_data,file_name = body,disp['filename']
            elif disp.get('name'):   fields[disp['name']] = body.decode('utf-8',errors='replace')
        if not file_data or not file_name: return err(self,'No file uploaded')
        safe   = re.sub(r'[^\w.\-]','_',file_name)
        unique = f"{int(time.time())}_{secrets.token_hex(4)}_{safe}"
        with open(os.path.join(UPLOAD_DIR,unique),'wb') as f: f.write(file_data)
        conn = get_db()
        cur = conn.execute(
            "INSERT INTO materials(classroom_id,uploader_id,filename,display_name,category,description,size,filetype) VALUES(?,?,?,?,?,?,?,?)",
            (cid,u['id'],unique,fields.get('displayName',file_name),
             fields.get('category','Other'),fields.get('description',''),len(file_data),guess_type(file_name))
        )
        mid = cur.lastrowid; conn.commit()
        m = conn.execute("SELECT * FROM materials WHERE id=?",(mid,)).fetchone()
        conn.close(); json_response(self,to_mat(m),201)

    def GET_download(self, mid):
        u = get_user(self)
        conn = get_db()
        m = conn.execute("SELECT * FROM materials WHERE id=?",(mid,)).fetchone()
        if not m: conn.close(); return err(self,'Not found',404)
        if u:
            conn.execute("INSERT INTO downloads(user_id,material_id) VALUES(?,?)",(u['id'],mid))
            conn.commit()
        conn.close()
        fp = os.path.join(UPLOAD_DIR, m['filename'])
        if not os.path.exists(fp): return err(self,'File missing',404)
        with open(fp,'rb') as f: data = f.read()
        mime,_ = mimetypes.guess_type(m['display_name'])
        mime = mime or 'application/octet-stream'
        dn = urllib.parse.quote(m['display_name'])
        self.send_response(200)
        self.send_header('Content-Type',mime)
        self.send_header('Content-Length',len(data))
        self.send_header('Content-Disposition',f'attachment; filename="{m["display_name"]}"; filename*=UTF-8\'\'{dn}')
        self.send_header('Access-Control-Allow-Origin','*')
        self.end_headers(); self.wfile.write(data)

    def DELETE_material(self, mid):
        u = require_auth(self,'faculty')
        if not u: return
        conn = get_db()
        m = conn.execute("SELECT * FROM materials WHERE id=? AND uploader_id=?",(mid,u['id'])).fetchone()
        if not m: conn.close(); return err(self,'Not found',404)
        fp = os.path.join(UPLOAD_DIR, m['filename'])
        if os.path.exists(fp): os.remove(fp)
        conn.execute("DELETE FROM downloads WHERE material_id=?",(mid,))
        conn.execute("DELETE FROM materials WHERE id=?",(mid,))
        conn.commit(); conn.close(); json_response(self,{'ok':True})

    # ── Announcements ──────────────────────────────────────────────────────
    def GET_announcements(self, cid):
        conn = get_db()
        rows = conn.execute("""
            SELECT a.*,u.name as author_name FROM announcements a
            JOIN users u ON u.id=a.author_id
            WHERE a.classroom_id=? ORDER BY a.created DESC
        """,(cid,)).fetchall()
        conn.close()
        json_response(self,[{'id':a['id'],'classroomId':a['classroom_id'],'title':a['title'],
                              'body':a['body'],'author':a['author_name'],'date':fmt_date(a['created'])} for a in rows])

    def POST_announcement(self, cid):
        u = require_auth(self,'faculty')
        if not u: return
        d = self._json()
        title,body = d.get('title','').strip(),d.get('body','').strip()
        if not title or not body: return err(self,'Title and body required')
        conn = get_db()
        cur = conn.execute("INSERT INTO announcements(classroom_id,author_id,title,body) VALUES(?,?,?,?)",
                           (cid,u['id'],title,body))
        aid = cur.lastrowid; conn.commit()
        a = conn.execute("SELECT a.*,u.name as author_name FROM announcements a JOIN users u ON u.id=a.author_id WHERE a.id=?",(aid,)).fetchone()
        conn.close()
        json_response(self,{'id':a['id'],'classroomId':a['classroom_id'],'title':a['title'],
                             'body':a['body'],'author':a['author_name'],'date':fmt_date(a['created'])},201)

    def DELETE_announcement(self, aid):
        u = require_auth(self,'faculty')
        if not u: return
        conn = get_db()
        a = conn.execute("SELECT * FROM announcements WHERE id=? AND author_id=?",(aid,u['id'])).fetchone()
        if not a: conn.close(); return err(self,'Not found',404)
        conn.execute("DELETE FROM announcements WHERE id=?",(aid,))
        conn.commit(); conn.close(); json_response(self,{'ok':True})

    # ── Downloads / Stats ──────────────────────────────────────────────────
    def GET_my_downloads(self):
        u = require_auth(self)
        if not u: return
        conn = get_db()
        rows = conn.execute("""
            SELECT d.*,m.display_name,m.filetype,m.category,c.code as class_code
            FROM downloads d JOIN materials m ON m.id=d.material_id
            JOIN classrooms c ON c.id=m.classroom_id
            WHERE d.user_id=? ORDER BY d.created DESC LIMIT 50
        """,(u['id'],)).fetchall()
        conn.close()
        json_response(self,[{'id':r['id'],'materialId':r['material_id'],'name':r['display_name'],
                              'filetype':r['filetype'],'category':r['category'],
                              'classCode':r['class_code'],'date':fmt_date(r['created'])} for r in rows])

    def GET_stats(self):
        u = require_auth(self)
        if not u: return
        conn = get_db()
        if u['role'] == 'faculty':
            classes  = conn.execute("SELECT COUNT(*) FROM classrooms WHERE owner_id=?",(u['id'],)).fetchone()[0]
            files    = conn.execute("SELECT COUNT(*) FROM materials m JOIN classrooms c ON c.id=m.classroom_id WHERE c.owner_id=?",(u['id'],)).fetchone()[0]
            students = conn.execute("SELECT COUNT(DISTINCT e.student_id) FROM enrollments e JOIN classrooms c ON c.id=e.classroom_id WHERE c.owner_id=? AND e.status='approved'",(u['id'],)).fetchone()[0]
            anns     = conn.execute("SELECT COUNT(*) FROM announcements WHERE author_id=?",(u['id'],)).fetchone()[0]
            pending  = conn.execute("SELECT COUNT(*) FROM enrollments e JOIN classrooms c ON c.id=e.classroom_id WHERE c.owner_id=? AND e.status='pending'",(u['id'],)).fetchone()[0]
            conn.close()
            json_response(self,{'classes':classes,'files':files,'students':students,'announcements':anns,'pending':pending})
        else:
            classes  = conn.execute("SELECT COUNT(*) FROM enrollments WHERE student_id=? AND status='approved'",(u['id'],)).fetchone()[0]
            pending  = conn.execute("SELECT COUNT(*) FROM enrollments WHERE student_id=? AND status='pending'",(u['id'],)).fetchone()[0]
            files    = conn.execute("SELECT COUNT(*) FROM materials m JOIN enrollments e ON e.classroom_id=m.classroom_id WHERE e.student_id=? AND e.status='approved'",(u['id'],)).fetchone()[0]
            downloads= conn.execute("SELECT COUNT(*) FROM downloads WHERE user_id=?",(u['id'],)).fetchone()[0]
            anns     = conn.execute("SELECT COUNT(*) FROM announcements a JOIN enrollments e ON e.classroom_id=a.classroom_id WHERE e.student_id=? AND e.status='approved'",(u['id'],)).fetchone()[0]
            conn.close()
            json_response(self,{'classes':classes,'pending':pending,'files':files,'downloads':downloads,'announcements':anns})

# ─── Main ─────────────────────────────────────────────────────────────────────
if __name__ == '__main__':
    init_db()
    server = http.server.ThreadingHTTPServer(('0.0.0.0', PORT), Handler)
    print(f"""
ClassVault running at http://localhost:{PORT}
Demo: faculty@university.edu / faculty123
Demo: student@university.edu / student123
""")
    server.serve_forever()
