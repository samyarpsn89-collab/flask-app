from flask import Flask, render_template, request, jsonify, send_file
import ast
import operator
import io
from PIL import Image, ImageFile
import base64
import uuid
import sqlite3
import os
import re
import math

# --------------------------
# App config
# --------------------------
app = Flask(__name__)
app.secret_key = os.getenv('SECRET_KEY', 'dev-only-change-me')

# Disable caching so UI updates show without manual refresh
@app.after_request
def add_no_cache(response):
    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '0'
    return response

# Limit pillow image size to avoid decompression bombs
Image.MAX_IMAGE_PIXELS = 10_000_000
ImageFile.LOAD_TRUNCATED_IMAGES = True

# Absolute DB path (env override for containers/production)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB = os.path.join(BASE_DIR, 'app.db')
DB_PATH = os.getenv('DB_PATH', DEFAULT_DB)

# Persian/Arabic digits normalization (kept for convenience)
DIGIT_MAP = str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789')

def to_ascii_digits(s: str) -> str:
    return (s or '').translate(DIGIT_MAP)

# --------------------------
# Database helpers
# --------------------------

def get_conn():
    return sqlite3.connect(DB_PATH, timeout=5)


def init_db():
    def ensure_column(conn, table, column, coldef):
        c = conn.cursor()
        c.execute(f"PRAGMA table_info({table})")
        cols = [r[1] for r in c.fetchall()]
        if column not in cols:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {coldef}")

    with get_conn() as conn:
        c = conn.cursor()
        c.execute("PRAGMA journal_mode=WAL;")
        c.execute(
            '''CREATE TABLE IF NOT EXISTS calculations (
                   id TEXT PRIMARY KEY,
                   expression TEXT,
                   result REAL,
                   timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
               )'''
        )
        c.execute(
            '''CREATE TABLE IF NOT EXISTS students (
                   id TEXT PRIMARY KEY,
                   first_name TEXT,
                   last_name TEXT,
                   age INTEGER,
                   grade TEXT
               )'''
        )
        # Migrations for new fields
        ensure_column(conn, 'students', 'address', 'TEXT')
        ensure_column(conn, 'students', 'email', 'TEXT')
        ensure_column(conn, 'students', 'father_name', 'TEXT')
        ensure_column(conn, 'students', 'mother_name', 'TEXT')
        ensure_column(conn, 'students', 'birth_place', 'TEXT')
        ensure_column(conn, 'students', 'national_id', 'TEXT')
        conn.commit()


init_db()


def add_calculation(expression, result):
    with get_conn() as conn:
        c = conn.cursor()
        calculation_id = str(uuid.uuid4())
        c.execute(
            "INSERT INTO calculations (id, expression, result) VALUES (?, ?, ?)",
            (calculation_id, expression, float(result)),
        )
        conn.commit()


def get_calculations(limit=10):
    with get_conn() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT expression, result FROM calculations ORDER BY timestamp DESC LIMIT ?",
            (limit,),
        )
        rows = c.fetchall()
    return [{'expression': r[0], 'result': r[1]} for r in rows]


def add_student(first_name, last_name, age, grade, address, email, father_name, mother_name, birth_place, national_id):
    with get_conn() as conn:
        c = conn.cursor()
        student_id = str(uuid.uuid4())
        c.execute(
            """
            INSERT INTO students (id, first_name, last_name, age, grade, address, email, father_name, mother_name, birth_place, national_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (student_id, first_name, last_name, int(age), grade, address, email, father_name, mother_name, birth_place, national_id),
        )
        conn.commit()
    return student_id


def get_students():
    with get_conn() as conn:
        c = conn.cursor()
        c.execute("""
            SELECT id, first_name, last_name, age, grade, address, email, father_name, mother_name, birth_place, national_id
            FROM students
        """)
        rows = c.fetchall()
    return [
        {
            'id': r[0],
            'first_name': r[1],
            'last_name': r[2],
            'age': r[3],
            'grade': r[4],
            'address': r[5],
            'email': r[6],
            'father_name': r[7],
            'mother_name': r[8],
            'birth_place': r[9],
            'national_id': r[10],
        }
        for r in rows
    ]


def delete_student_db(student_id):
    with get_conn() as conn:
        c = conn.cursor()
        c.execute("DELETE FROM students WHERE id = ?", (student_id,))
        conn.commit()


# --------------------------
# Utility logic
# --------------------------

# Calculator safety limits
MAX_EXPR_LEN = 200
MAX_ABS_VALUE = 10 ** 9
MAX_EXPONENT = 13


def safe_calculate(expression: str):
    """Safely evaluate a math expression using AST with limits."""
    expression = (expression or '').strip()
    if not expression or len(expression) > MAX_EXPR_LEN:
        raise ValueError("Expression is empty or too long")

    allowed_ops = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.Pow: operator.pow,
        ast.USub: operator.neg,
        ast.UAdd: operator.pos,
    }

    allowed_funcs = {
        'sin': math.sin,
        'cos': math.cos,
        'tan': math.tan,
        'sqrt': math.sqrt,
        'log10': math.log10,
        'log': math.log,  # natural log
        'ln': math.log,   # alias for natural log
        'abs': abs,
    }

    allowed_consts = {
        'pi': math.pi,
        'e': math.e,
    }

    def ensure_bounds(x):
        if isinstance(x, (int, float)) and (math.isfinite(x)):
            if abs(x) > MAX_ABS_VALUE:
                raise ValueError("Value is out of allowed range")
        elif isinstance(x, (int, float)) and not math.isfinite(x):
            raise ValueError("Non-finite result")
        return x

    def eval_node(node):
        # Literals
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float)):
                return ensure_bounds(node.value)
            raise ValueError("Only numbers are allowed")
        # Binary operations + - * / **
        if isinstance(node, ast.BinOp):
            if type(node.op) not in allowed_ops:
                raise ValueError("Invalid operator")
            left = eval_node(node.left)
            right = eval_node(node.right)
            if isinstance(node.op, ast.Pow):
                if not isinstance(right, (int, float)) or abs(right) > MAX_EXPONENT:
                    raise ValueError("Exponent is out of allowed range")
            return ensure_bounds(allowed_ops[type(node.op)](left, right))
        # Unary + -
        if isinstance(node, ast.UnaryOp):
            if type(node.op) not in allowed_ops:
                raise ValueError("Invalid operator")
            return ensure_bounds(allowed_ops[type(node.op)](eval_node(node.operand)))
        # Constants like pi, e
        if isinstance(node, ast.Name):
            if node.id in allowed_consts:
                return allowed_consts[node.id]
            raise ValueError("Unknown name: %s" % node.id)
        # Function calls like sin(x), sqrt(x)
        if isinstance(node, ast.Call):
            # Only allow simple name calls like sin(x)
            if not isinstance(node.func, ast.Name):
                raise ValueError("Invalid function call")
            fname = node.func.id
            if fname not in allowed_funcs:
                raise ValueError("Function not allowed: %s" % fname)
            # 1 arg only for safety
            if len(node.args) != 1 or node.keywords:
                raise ValueError("Invalid function arguments")
            argv = eval_node(node.args[0])
            # domain checks for log/sqrt
            if fname in ('log', 'ln', 'log10') and argv <= 0:
                raise ValueError("Log domain error")
            if fname == 'sqrt' and argv < 0:
                raise ValueError("Sqrt domain error")
            val = allowed_funcs[fname](argv)
            return ensure_bounds(val)
        raise ValueError("Invalid expression")

    try:
        tree = ast.parse(expression, mode='eval')
        return eval_node(tree.body)
    except Exception as e:
        raise ValueError(f"Calculation error: {str(e)}")


def generate_fibonacci(n: int):
    if n <= 0:
        return []
    if n == 1:
        return [0]
    seq = [0, 1]
    for i in range(2, n):
        seq.append(seq[i - 1] + seq[i - 2])
    return seq


def calculate_interest(principal: float, interest_rate: float, months: int, interest_type='compound'):
    monthly_rate = interest_rate / 100
    results = []
    total_interest = 0.0

    if interest_type == 'simple':
        monthly_interest = principal * monthly_rate
        total_interest = monthly_interest * months
        for i in range(1, months + 1):
            balance = principal + (monthly_interest * i)
            results.append({'month': i, 'interest': round(monthly_interest, 2), 'balance': round(balance, 2)})
        final_amount = principal + total_interest
    else:
        current_balance = principal
        for i in range(1, months + 1):
            monthly_interest = current_balance * monthly_rate
            total_interest += monthly_interest
            current_balance += monthly_interest
            results.append({'month': i, 'interest': round(monthly_interest, 2), 'balance': round(current_balance, 2)})
        final_amount = current_balance

    return results, round(total_interest, 2), round(final_amount, 2)


# --------------------------
# Routes
# --------------------------

@app.route('/')
def index():
    return render_template('index.html')


@app.route('/calculator', methods=['GET', 'POST'])
def calculator():
    if request.method == 'POST':
        data = request.get_json(silent=True) or {}
        expression = str(data.get('expression', '')).strip()
        try:
            result = safe_calculate(expression)
            add_calculation(expression, result)
            return jsonify({'result': result, 'error': None})
        except Exception as e:
            return jsonify({'result': None, 'error': str(e)}), 400

    calculations = get_calculations()
    return render_template('calculator.html', calculations=calculations)


@app.route('/drawing')
def drawing():
    return render_template('drawing.html')


@app.route('/save_drawing', methods=['POST'])
def save_drawing():
    try:
        data = request.get_json(silent=True) or {}
        raw = data.get('image', '')
        if not raw:
            return jsonify({'error': 'No image provided'}), 400

        # data URL header check and base64 extraction
        if ',' in raw:
            header, b64 = raw.split(',', 1)
            if not header.lower().startswith('data:image/'):
                return jsonify({'error': 'Invalid image format'}), 400
        else:
            b64 = raw

        decoded = base64.b64decode(b64, validate=True)

        # Size limit check BEFORE opening
        if len(decoded) > 5 * 1024 * 1024:
            return jsonify({'error': 'Image size exceeds the allowed limit'}), 400

        # Verify image to guard against corruption and bombs
        with Image.open(io.BytesIO(decoded)) as im:
            im.verify()

        # Re-open and convert to PNG
        with Image.open(io.BytesIO(decoded)) as im:
            im = im.convert('RGBA')
            img_io = io.BytesIO()
            im.save(img_io, 'PNG', optimize=True)
            img_io.seek(0)

        return send_file(img_io, mimetype='image/png', as_attachment=True, download_name='drawing.png')
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/student', methods=['GET', 'POST'])
def student():
    if request.method == 'POST':
        data = request.get_json(silent=True) or {}
        first_name = str(data.get('first_name', '')).strip()
        last_name = str(data.get('last_name', '')).strip()
        age_str = to_ascii_digits(str(data.get('age', '')).strip())
        grade = str(data.get('grade', '')).strip()
        address = str(data.get('address', '')).strip()
        email = str(data.get('email', '')).strip()
        father_name = str(data.get('father_name', '')).strip()
        mother_name = str(data.get('mother_name', '')).strip()
        birth_place = str(data.get('birth_place', '')).strip()
        national_id = to_ascii_digits(str(data.get('national_id', '')).strip())

        errors = []
        if not first_name:
            errors.append('First name is required')
        if not last_name:
            errors.append('Last name is required')
        if not age_str.isdigit():
            errors.append('Age must be a number')
        else:
            age = int(age_str)
            if age < 5 or age > 100:
                errors.append('Age must be between 5 and 100')
        if not grade:
            errors.append('Grade is required')
        if not address:
            errors.append('Address is required')
        email_pattern = r'^[^@\s]+@[^@\s]+\.[^@\s]+$'
        if not email or not re.match(email_pattern, email):
            errors.append('Invalid email')
        if not father_name:
            errors.append('Father name is required')
        if not mother_name:
            errors.append('Mother name is required')
        if not birth_place:
            errors.append('Birth place is required')
        if not national_id.isdigit() or len(national_id) != 10:
            errors.append('National ID must be a 10-digit number')

        if errors:
            return jsonify({'errors': errors}), 400

        student_id = add_student(first_name, last_name, age, grade, address, email, father_name, mother_name, birth_place, national_id)
        return jsonify({'success': True, 'student': {
            'id': student_id,
            'first_name': first_name,
            'last_name': last_name,
            'age': age,
            'grade': grade,
            'address': address,
            'email': email,
            'father_name': father_name,
            'mother_name': mother_name,
            'birth_place': birth_place,
            'national_id': national_id,
        }})

    students = get_students()
    return render_template('student.html', students=students)


@app.route('/delete_student/<student_id>', methods=['DELETE'])
def delete_student(student_id):
    delete_student_db(student_id)
    return jsonify({'success': True})


@app.route('/fibonacci', methods=['GET', 'POST'])
def fibonacci():
    if request.method == 'POST':
        data = request.get_json(silent=True) or {}
        n = data.get('n')
        try:
            n = int(to_ascii_digits(str(n)))
            if n <= 0:
                return jsonify({'error': 'Number must be greater than zero'}), 400
            if n > 1000:
                return jsonify({'error': 'Number must not be greater than 1000'}), 400
            return jsonify({'sequence': generate_fibonacci(n)})
        except Exception:
            return jsonify({'error': 'Please enter a valid number'}), 400

    return render_template('fibonacci.html')


@app.route('/download_fibonacci/<int:n>')
def download_fibonacci(n):
    try:
        if n <= 0 or n > 1000:
            return jsonify({'error': 'Invalid number'}), 400
        sequence = generate_fibonacci(n)
        csv_content = "Index,Fibonacci Number\n"
        for i, num in enumerate(sequence):
            csv_content += f"{i+1},{num}\n"
        return send_file(io.BytesIO(csv_content.encode('utf-8')), mimetype='text/csv', as_attachment=True, download_name=f'fibonacci_sequence_{n}.csv')
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/interest', methods=['GET', 'POST'])
def interest():
    if request.method == 'POST':
        data = request.get_json(silent=True) or {}
        try:
            principal = float(to_ascii_digits(str(data.get('principal', 0))))
            interest_rate = float(to_ascii_digits(str(data.get('interest_rate', 0))))
            months = int(to_ascii_digits(str(data.get('months', 0))))
            interest_type = str(data.get('interest_type', 'compound'))
            if principal <= 0 or interest_rate <= 0 or months <= 0:
                return jsonify({'error': 'Values must be greater than zero'}), 400
            results, total_interest, final_amount = calculate_interest(principal, interest_rate, months, interest_type)
            return jsonify({'results': results, 'total_interest': total_interest, 'final_amount': final_amount})
        except Exception as e:
            return jsonify({'error': str(e)}), 400

    return render_template('interest.html')


if __name__ == '__main__':
    port = int(os.getenv('PORT', '5000'))
    debug = os.getenv('FLASK_DEBUG') == '1'
    use_ngrok = os.getenv('USE_NGROK') == '1'

    if use_ngrok:
        try:
            from pyngrok import ngrok, conf  # imported lazily
            token = os.getenv('NGROK_AUTHTOKEN', '').strip()
            region = os.getenv('NGROK_REGION', 'us').strip() or 'us'
            if token:
                cfg = conf.PyngrokConfig(auth_token=token, region=region)
                public_url = ngrok.connect(port, pyngrok_config=cfg).public_url
            else:
                public_url = ngrok.connect(port).public_url
            print(f" * ngrok tunnel is live at {public_url}")
            # Persist URL for automation/QR generation
            try:
                url_file_path = os.path.join(BASE_DIR, 'public_url.txt')
                with open(url_file_path, 'w', encoding='utf-8') as f:
                    f.write(public_url)
            except Exception as _:
                pass
        except Exception as e:
            print(f" * ngrok disabled due to error: {e}")

    app.run(host='0.0.0.0', port=port, debug=debug, use_reloader=False)