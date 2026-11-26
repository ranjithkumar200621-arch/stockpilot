import csv
import io
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, Response, abort, flash, g, redirect, render_template, request, session, url_for

SCHEMA = '''
CREATE TABLE IF NOT EXISTS products(id INTEGER PRIMARY KEY, sku TEXT NOT NULL UNIQUE, name TEXT NOT NULL, category TEXT NOT NULL, price_cents INTEGER NOT NULL CHECK(price_cents>=0), cost_cents INTEGER NOT NULL CHECK(cost_cents>=0), stock INTEGER NOT NULL CHECK(stock>=0), reorder_level INTEGER NOT NULL CHECK(reorder_level>=0));
CREATE TABLE IF NOT EXISTS sales(id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id), quantity INTEGER NOT NULL CHECK(quantity>0), unit_price_cents INTEGER NOT NULL, unit_cost_cents INTEGER NOT NULL, sold_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS movements(id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id), change INTEGER NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL);
'''


def cents(raw):
    from decimal import Decimal, InvalidOperation
    try:
        value = Decimal(raw)
        if not value.is_finite() or value < 0 or value != value.quantize(Decimal('0.01')):
            raise ValueError
        return int(value * 100)
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError('Enter a valid nonnegative amount with at most two decimal places.') from None


def create_app(config=None):
    app = Flask(__name__)
    app.config.update(SECRET_KEY=os.environ.get('SECRET_KEY', 'dev-only-change-me'), DATABASE=os.environ.get('DATABASE', str(Path(__file__).with_name('stockpilot.db'))), CURRENCY_SYMBOL=os.environ.get('CURRENCY_SYMBOL', '$'))
    if config:
        app.config.update(config)

    def db():
        if 'db' not in g:
            g.db = sqlite3.connect(app.config['DATABASE'], timeout=30)
            g.db.row_factory = sqlite3.Row
            g.db.execute('PRAGMA foreign_keys=ON')
        return g.db

    @app.teardown_appcontext
    def close(_):
        connection = g.pop('db', None)
        if connection:
            connection.close()

    @app.before_request
    def csrf_guard():
        import secrets
        if 'csrf' not in session:
            session['csrf'] = secrets.token_hex(16)
        if request.method == 'POST' and not secrets.compare_digest(request.form.get('csrf', ''), session['csrf']):
            abort(400)

    @app.context_processor
    def helpers():
        return {'csrf': session.get('csrf'), 'money': lambda value: f"{app.config['CURRENCY_SYMBOL']}{value / 100:,.2f}"}

    @app.get('/')
    def dashboard():
        summary = db().execute('''SELECT COUNT(*) product_count, COALESCE(SUM(stock),0) units,
            COALESCE(SUM(stock*cost_cents),0) inventory_value,
            COALESCE(SUM(CASE WHEN stock<=reorder_level THEN 1 ELSE 0 END),0) low_count FROM products''').fetchone()
        sales = db().execute('''SELECT COALESCE(SUM(quantity*unit_price_cents),0) revenue,
            COALESCE(SUM(quantity*(unit_price_cents-unit_cost_cents)),0) profit,
            COALESCE(SUM(quantity),0) units_sold FROM sales''').fetchone()
        low = db().execute('SELECT * FROM products WHERE stock<=reorder_level ORDER BY stock, name LIMIT 8').fetchall()
        recent = db().execute('''SELECT s.*,p.name,p.sku FROM sales s JOIN products p ON p.id=s.product_id ORDER BY s.id DESC LIMIT 8''').fetchall()
        return render_template('dashboard.html', summary=summary, sales=sales, low=low, recent=recent)

    @app.get('/products')
    def products():
        query = request.args.get('q', '').strip()
        rows = db().execute('SELECT * FROM products WHERE name LIKE ? OR sku LIKE ? ORDER BY name', (f'%{query}%', f'%{query}%')).fetchall()
        return render_template('products.html', products=rows, query=query)

    @app.route('/products/new', methods=['GET', 'POST'])
    def new_product():
        if request.method == 'POST':
            try:
                sku = request.form['sku'].strip().upper()
                name = request.form['name'].strip()
                category = request.form['category'].strip()
                price = cents(request.form['price'])
                cost = cents(request.form['cost'])
                stock = int(request.form['stock'])
                reorder = int(request.form['reorder_level'])
                if not sku or not name or not category or stock < 0 or reorder < 0:
                    raise ValueError('Complete every field with valid values.')
                with db():
                    product_id = db().execute('INSERT INTO products(sku,name,category,price_cents,cost_cents,stock,reorder_level) VALUES(?,?,?,?,?,?,?)', (sku, name, category, price, cost, stock, reorder)).lastrowid
                    db().execute('INSERT INTO movements(product_id,change,reason,created_at) VALUES(?,?,?,?)', (product_id, stock, 'initial stock', datetime.now(timezone.utc).isoformat()))
                return redirect(url_for('products'))
            except (ValueError, sqlite3.IntegrityError) as exc:
                flash(str(exc) if not isinstance(exc, sqlite3.IntegrityError) else 'SKU already exists.')
        return render_template('new_product.html')

    @app.get('/products/<int:product_id>')
    def product(product_id):
        item = db().execute('SELECT * FROM products WHERE id=?', (product_id,)).fetchone()
        if not item:
            abort(404)
        movements = db().execute('SELECT * FROM movements WHERE product_id=? ORDER BY id DESC LIMIT 20', (product_id,)).fetchall()
        return render_template('product.html', product=item, movements=movements)

    @app.post('/products/<int:product_id>/edit')
    def edit_product(product_id):
        name = request.form.get('name', '').strip()
        category = request.form.get('category', '').strip()
        try:
            price = cents(request.form['price'])
            cost = cents(request.form['cost'])
            reorder = int(request.form['reorder_level'])
            if not name or not category or reorder < 0:
                raise ValueError('Complete every field with valid values.')
        except (ValueError, KeyError) as exc:
            flash(str(exc))
            return redirect(url_for('product', product_id=product_id))
        with db():
            updated = db().execute('UPDATE products SET name=?,category=?,price_cents=?,cost_cents=?,reorder_level=? WHERE id=?',
                                   (name, category, price, cost, reorder, product_id))
            if updated.rowcount == 0:
                abort(404)
        return redirect(url_for('product', product_id=product_id))

    @app.post('/products/<int:product_id>/adjust')
    def adjust_stock(product_id):
        try:
            quantity = int(request.form['change'])
            reason = request.form['reason'].strip()
            if quantity == 0 or not reason:
                raise ValueError
        except (ValueError, KeyError):
            abort(400)
        now = datetime.now(timezone.utc).isoformat()
        with db():
            updated = db().execute('UPDATE products SET stock=stock+? WHERE id=? AND stock+?>=0',
                                   (quantity, product_id, quantity))
            if updated.rowcount == 0:
                flash('Adjustment exceeds available stock or product is missing.')
                return redirect(url_for('product', product_id=product_id))
            db().execute('INSERT INTO movements(product_id,change,reason,created_at) VALUES(?,?,?,?)',
                         (product_id, quantity, reason, now))
        return redirect(url_for('product', product_id=product_id))

    @app.post('/products/<int:product_id>/restock')
    def restock(product_id):
        try:
            quantity = int(request.form['quantity'])
            if quantity <= 0:
                raise ValueError
        except (ValueError, KeyError):
            abort(400)
        now = datetime.now(timezone.utc).isoformat()
        with db():
            updated = db().execute('UPDATE products SET stock=stock+? WHERE id=?', (quantity, product_id))
            if updated.rowcount == 0:
                abort(404)
            db().execute('INSERT INTO movements(product_id,change,reason,created_at) VALUES(?,?,?,?)', (product_id, quantity, 'restock', now))
        return redirect(url_for('product', product_id=product_id))

    @app.route('/sales', methods=['GET', 'POST'])
    def sales():
        if request.method == 'POST':
            try:
                product_id = int(request.form['product_id'])
                quantity = int(request.form['quantity'])
                if quantity <= 0:
                    raise ValueError
            except ValueError:
                abort(400)
            now = datetime.now(timezone.utc).isoformat()
            with db():
                item = db().execute('SELECT * FROM products WHERE id=?', (product_id,)).fetchone()
                if not item:
                    abort(404)
                updated = db().execute('UPDATE products SET stock=stock-? WHERE id=? AND stock>=?', (quantity, product_id, quantity))
                if updated.rowcount == 0:
                    flash('Insufficient stock for this sale.')
                    return redirect(url_for('sales'))
                db().execute('INSERT INTO sales(product_id,quantity,unit_price_cents,unit_cost_cents,sold_at) VALUES(?,?,?,?,?)', (product_id, quantity, item['price_cents'], item['cost_cents'], now))
                db().execute('INSERT INTO movements(product_id,change,reason,created_at) VALUES(?,?,?,?)', (product_id, -quantity, 'sale', now))
            return redirect(url_for('sales'))
        items = db().execute('SELECT * FROM products ORDER BY name').fetchall()
        history = db().execute('SELECT s.*,p.name,p.sku FROM sales s JOIN products p ON p.id=s.product_id ORDER BY s.id DESC LIMIT 50').fetchall()
        return render_template('sales.html', products=items, history=history)

    @app.get('/reports')
    def reports():
        top = db().execute('''SELECT p.name, p.sku, COALESCE(SUM(s.quantity),0) units,
            COALESCE(SUM(s.quantity*s.unit_price_cents),0) revenue,
            COALESCE(SUM(s.quantity*(s.unit_price_cents-s.unit_cost_cents)),0) profit
            FROM products p LEFT JOIN sales s ON s.product_id=p.id GROUP BY p.id ORDER BY revenue DESC''').fetchall()
        return render_template('reports.html', top=top)

    @app.get('/export/sales.csv')
    def export_sales():
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(['sale_id', 'sold_at_utc', 'sku', 'product', 'quantity', 'revenue', 'profit'])
        for row in db().execute('''SELECT s.*,p.sku,p.name FROM sales s JOIN products p ON p.id=s.product_id ORDER BY s.id'''):
            writer.writerow([row['id'], row['sold_at'], row['sku'], row['name'], row['quantity'], f"{row['quantity']*row['unit_price_cents']/100:.2f}", f"{row['quantity']*(row['unit_price_cents']-row['unit_cost_cents'])/100:.2f}"])
        return Response(output.getvalue(), mimetype='text/csv', headers={'Content-Disposition': 'attachment; filename=sales.csv'})

    with app.app_context():
        db().executescript(SCHEMA)
    return app


app = create_app()

if __name__ == '__main__':
    app.run(debug=True)
