import calendar
import os
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps

import bcrypt
import psycopg2
from psycopg2 import errors
from psycopg2.extras import RealDictCursor
from flask import Flask, render_template, request, redirect, url_for, session, flash

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'cmpe341_fallback_secret_key')

DB_HOST = os.environ.get('DB_HOST', 'localhost')
DB_PORT = os.environ.get('DB_PORT', '5432')
DB_NAME = os.environ.get('DB_NAME', 'realestate_db')
DB_USER = os.environ.get('DB_USER', 'postgres')
DB_PASS = os.environ.get('DB_PASSWORD', 'adminpassword123')

PROPERTY_TYPES = ['Apartment', 'Villa', 'Office', 'Commercial']
STATUSES = ['Available', 'Rented', 'Sold']


def get_db():
    return psycopg2.connect(
        host=DB_HOST,
        port=DB_PORT,
        dbname=DB_NAME,
        user=DB_USER,
        password=DB_PASS,
        cursor_factory=RealDictCursor,
    )


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if 'user_id' not in session:
            return redirect(url_for('login'))
        return view(*args, **kwargs)
    return wrapped


def read_property_form():
    """Read the property form; empty amounts become 0 (columns are NOT NULL DEFAULT 0)."""
    f = request.form
    return (
        f['status'],
        f['address'].strip(),
        f['city'].strip(),
        f['postal_code'].strip(),
        f['property_type'],
        f.get('rent_amount') or 0,
        f.get('sale_amount') or 0,
        f['agent_id'],
        f['o_id'],
    )


def load_people(cur):
    cur.execute("SELECT O_id, Fname || ' ' || L_name AS Name FROM Owner ORDER BY O_id;")
    owners = cur.fetchall()
    cur.execute("SELECT Agent_id, Fname || ' ' || L_name AS Name FROM Agent ORDER BY Agent_id;")
    agents = cur.fetchall()
    return owners, agents


def render_form(action, prop, form=None):
    with get_db() as conn, conn.cursor() as cur:
        owners, agents = load_people(cur)
    conn.close()
    return render_template('property_form.html', action=action, property=prop, form=form,
                           owners=owners, agents=agents,
                           property_types=PROPERTY_TYPES, statuses=STATUSES)


@app.route('/')
def index():
    if 'user_id' in session:
        return redirect(url_for('dashboard'))
    return redirect(url_for('login'))


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form['username']
        password = request.form['password']

        conn = get_db()
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM Users WHERE username = %s;", (username,))
            user = cur.fetchone()
        conn.close()

        if user and bcrypt.checkpw(password.encode('utf-8'), user['password_hash'].encode('utf-8')):
            session['user_id'] = user['user_id']
            session['username'] = user['username']
            session['role'] = user['role']
            flash('Login successful!', 'success')
            return redirect(url_for('dashboard'))
        flash('Invalid username or password.', 'danger')

    return render_template('login.html')


@app.route('/logout')
def logout():
    session.clear()
    flash('Logged out successfully.', 'info')
    return redirect(url_for('login'))


@app.route('/dashboard')
@login_required
def dashboard():
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute("""
            SELECT p.Property_id, p.Status, p.Property_address, p.City, p.Postal_code,
                   p.Property_type, p.Rent_amount, p.Sale_amount,
                   o.Fname || ' ' || o.L_name AS Owner_Name,
                   a.Fname || ' ' || a.L_name AS Agent_Name
            FROM Property p
            JOIN Owner o ON p.O_id = o.O_id
            JOIN Agent a ON p.Agent_id = a.Agent_id
            ORDER BY p.Property_id ASC;
        """)
        properties = cur.fetchall()
    conn.close()
    return render_template('dashboard.html', properties=properties)


@app.route('/property/add', methods=['GET', 'POST'])
@login_required
def add_property():
    if request.method == 'POST':
        values = read_property_form()
        conn = get_db()
        try:
            with conn, conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO Property (Status, Property_address, City, Postal_code, Property_type,
                                          Rent_amount, Sale_amount, Agent_id, O_id)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING Property_id;
                """, values)
                new_id = cur.fetchone()['property_id']
        except psycopg2.Error as e:
            flash(f'Property could not be added: {e.diag.message_primary}', 'danger')
            return render_form('Add', None, request.form)
        finally:
            conn.close()
        flash(f'Property #{new_id} added successfully!', 'success')
        return redirect(url_for('dashboard'))

    return render_form('Add', None)


@app.route('/property/edit/<int:id>', methods=['GET', 'POST'])
@login_required
def edit_property(id):
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM Property WHERE Property_id = %s;", (id,))
        prop = cur.fetchone()
    if prop is None:
        conn.close()
        flash(f'Property #{id} does not exist.', 'warning')
        return redirect(url_for('dashboard'))

    if request.method == 'POST':
        values = read_property_form()
        try:
            with conn, conn.cursor() as cur:
                cur.execute("""
                    UPDATE Property
                    SET Status = %s, Property_address = %s, City = %s, Postal_code = %s,
                        Property_type = %s, Rent_amount = %s, Sale_amount = %s,
                        Agent_id = %s, O_id = %s
                    WHERE Property_id = %s;
                """, values + (id,))
        except psycopg2.Error as e:
            flash(f'Property could not be updated: {e.diag.message_primary}', 'danger')
            return render_form('Edit', prop, request.form)
        finally:
            conn.close()
        flash(f'Property #{id} updated successfully!', 'success')
        return redirect(url_for('dashboard'))

    conn.close()
    return render_form('Edit', prop)


@app.route('/property/delete/<int:id>', methods=['POST'])
@login_required
def delete_property(id):
    if session.get('role') != 'admin':
        flash('Permission denied. Only admins can delete properties.', 'danger')
        return redirect(url_for('dashboard'))

    conn = get_db()
    try:
        with conn, conn.cursor() as cur:
            cur.execute("DELETE FROM Property WHERE Property_id = %s;", (id,))
            deleted = cur.rowcount
    except (errors.RestrictViolation, errors.ForeignKeyViolation):
        flash(f'Property #{id} cannot be deleted because it has lease/sale agreements '
              '(ON DELETE RESTRICT).', 'danger')
        return redirect(url_for('dashboard'))
    finally:
        conn.close()

    if deleted:
        flash(f'Property #{id} deleted successfully!', 'success')
    else:
        flash(f'Property #{id} does not exist.', 'warning')
    return redirect(url_for('dashboard'))


# Kira artış ekranı eklendi
def add_months(day, count):
    month = day.month - 1 + count
    year, month = day.year + month // 12, month % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def len_months(start, end):
    return (end.year - start.year) * 12 + end.month - start.month


def get_contract(cur, id, lock=False):
    cur.execute("""
        SELECT l.*, p.Property_address, p.City, t.Fname || ' ' || t.L_name AS Tenant_Name,
               (SELECT MAX(Payment_date) FROM Payment
                WHERE Lease_id = l.Lease_id AND Payment_type = 'Monthly Rent') AS Last_rent
        FROM Lease_agreement l
        JOIN Property p ON l.Property_id = p.Property_id
        JOIN Tenant t ON l.Tenant_id = t.Tenant_id
        WHERE l.Lease_id = %s AND l.Contract_type = 'Rent'
    """ + (" FOR UPDATE OF l;" if lock else ";"), (id,))
    return cur.fetchone()


def raise_dates(contract):
    total = len_months(contract['start_date'], contract['end_date'] + timedelta(days=1))
    days = [add_months(contract['start_date'], i) for i in range(1, total)]
    return [d for d in days if contract['last_rent'] is None or d > contract['last_rent']]


@app.route('/contracts')
@login_required
def contracts():
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute("""
            SELECT l.Lease_id, l.Contract_type, l.Start_date, l.End_date, l.Rent_amount, l.Amount,
                   p.Property_address, p.City, t.Fname || ' ' || t.L_name AS Tenant_Name
            FROM Lease_agreement l
            JOIN Property p ON l.Property_id = p.Property_id
            JOIN Tenant t ON l.Tenant_id = t.Tenant_id
            ORDER BY l.Property_id, l.Start_date;
        """)
        rows = cur.fetchall()
        undo = {c['lease_id'] for c in rows if get_change(cur, c['lease_id'])}
    conn.close()
    return render_template('contracts.html', contracts=rows, today=date.today(), undo=undo)


@app.route('/contracts/<int:id>/raise', methods=['GET', 'POST'])
@login_required
def raise_rent(id):
    conn = get_db()
    try:
        with conn, conn.cursor() as cur:
            contract = get_contract(cur, id, lock=request.method == 'POST')
            if contract is None or contract['end_date'] < date.today():
                flash('Only active rental contracts can be changed.', 'warning')
                return redirect(url_for('contracts'))
            dates = raise_dates(contract)
            if request.method == 'POST':
                try:
                    new_rent = Decimal(request.form['new_rent'])
                    start = date.fromisoformat(request.form['start_date'])
                except (InvalidOperation, ValueError):
                    new_rent, start = None, None
                if new_rent is None or not new_rent.is_finite() or new_rent <= 0 or new_rent == contract['rent_amount']:
                    flash('The new rent must be positive and different from the current rent.', 'danger')
                elif start not in dates:
                    flash('Choose a start month from the list.', 'danger')
                else:
                    old_months = len_months(contract['start_date'], start)
                    new_months = len_months(start, contract['end_date'] + timedelta(days=1))
                    cur.execute("""
                        UPDATE Lease_agreement SET End_date = %s, Amount = %s WHERE Lease_id = %s;
                    """, (start - timedelta(days=1), contract['rent_amount'] * old_months, id))
                    cur.execute("""
                        INSERT INTO Lease_agreement (Contract_type, Amount, Start_date, Deposit, End_date,
                                                     Rent_amount, Property_id, Tenant_id)
                        VALUES ('Rent', %s, %s, 0, %s, %s, %s, %s)
                        RETURNING Lease_id;
                    """, (new_rent * new_months, start, contract['end_date'], new_rent,
                          contract['property_id'], contract['tenant_id']))
                    new_id = cur.fetchone()['lease_id']
                    flash(f'Contract #{id} ended. Contract #{new_id} starts with the new rent.', 'success')
                    return redirect(url_for('contracts'))
    except psycopg2.Error as e:
        flash(f'Rent could not be changed: {e.diag.message_primary}', 'danger')
        return redirect(url_for('contracts'))
    finally:
        conn.close()
    return render_template('raise_rent.html', contract=contract, dates=dates, form=request.form)


# Geri alma eklendi
def get_change(cur, id):
    cur.execute("""
        SELECT n.Lease_id, n.End_date, o.Lease_id AS Old_id, o.Start_date AS Old_start, o.Rent_amount AS Old_rent
        FROM Lease_agreement n
        JOIN Lease_agreement o ON o.Property_id = n.Property_id AND o.Tenant_id = n.Tenant_id
             AND o.Contract_type = 'Rent' AND o.End_date = n.Start_date - 1
        WHERE n.Lease_id = %s AND n.Contract_type = 'Rent' AND n.Deposit = 0
          AND NOT EXISTS (SELECT 1 FROM Payment WHERE Lease_id = n.Lease_id)
          AND NOT EXISTS (SELECT 1 FROM Lease_agreement x WHERE x.Property_id = n.Property_id
                          AND x.Tenant_id = n.Tenant_id AND x.Start_date > n.Start_date)
        FOR UPDATE OF n, o;
    """, (id,))
    return cur.fetchone()


@app.route('/contracts/<int:id>/undo', methods=['POST'])
@login_required
def undo_rent(id):
    if session.get('role') != 'admin':
        flash('Permission denied. Only admins can undo a rent change.', 'danger')
        return redirect(url_for('contracts'))
    conn = get_db()
    try:
        with conn, conn.cursor() as cur:
            change = get_change(cur, id)
            if change is None:
                flash('This contract has no rent change that can be undone.', 'warning')
                return redirect(url_for('contracts'))
            months = len_months(change['old_start'], change['end_date'] + timedelta(days=1))
            cur.execute("DELETE FROM Lease_agreement WHERE Lease_id = %s;", (id,))
            cur.execute("UPDATE Lease_agreement SET End_date = %s, Amount = %s WHERE Lease_id = %s;",
                        (change['end_date'], change['old_rent'] * months, change['old_id']))
        flash(f'Rent change undone. Contract #{change["old_id"]} is active again.', 'success')
    except psycopg2.Error as e:
        flash(f'Rent change could not be undone: {e.diag.message_primary}', 'danger')
    finally:
        conn.close()
    return redirect(url_for('contracts'))


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=os.environ.get('FLASK_DEBUG') == '1')
