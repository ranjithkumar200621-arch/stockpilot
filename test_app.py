import sqlite3

from app import create_app


def setup(tmp_path):
    app = create_app({'TESTING': True, 'DATABASE': str(tmp_path / 'test.db'), 'SECRET_KEY': 'test'})
    client = app.test_client()
    client.get('/')
    with client.session_transaction() as session:
        return app, client, session['csrf']


def test_inventory_sale_restock_and_report(tmp_path):
    app, client, csrf = setup(tmp_path)
    result = client.post('/products/new', data={'csrf': csrf, 'sku': 'MUG-1', 'name': 'Mug', 'category': 'Home', 'price': '12.50', 'cost': '5.00', 'stock': '5', 'reorder_level': '2'})
    assert result.status_code == 302
    assert client.post('/sales', data={'csrf': csrf, 'product_id': '1', 'quantity': '3'}).status_code == 302
    assert client.post('/sales', data={'csrf': csrf, 'product_id': '1', 'quantity': '5'}, follow_redirects=True).status_code == 200
    assert client.post('/products/1/restock', data={'csrf': csrf, 'quantity': '4'}).status_code == 302
    with sqlite3.connect(app.config['DATABASE']) as db:
        assert db.execute('SELECT stock FROM products').fetchone()[0] == 6
        assert db.execute('SELECT COUNT(*) FROM sales').fetchone()[0] == 1
    assert b'$37.50' in client.get('/reports').data
    export = client.get('/export/sales.csv')
    assert b'MUG-1' in export.data and b'37.50' in export.data


def test_invalid_input_and_csrf(tmp_path):
    _, client, csrf = setup(tmp_path)
    data = {'csrf': csrf, 'sku': 'A', 'name': 'Item', 'category': 'Test', 'price': '1.234', 'cost': '1', 'stock': '2', 'reorder_level': '1'}
    response = client.post('/products/new', data=data, follow_redirects=True)
    assert response.status_code == 200
    assert b'valid nonnegative amount' in response.data
    assert client.post('/products/new', data={'sku': 'B'}).status_code == 400


def test_product_edit_and_stock_adjustment(tmp_path):
    app, client, csrf = setup(tmp_path)
    client.post('/products/new', data={'csrf': csrf, 'sku': 'LAMP', 'name': 'Lamp', 'category': 'Home', 'price': '20.00', 'cost': '8.00', 'stock': '5', 'reorder_level': '2'})
    assert client.post('/products/1/edit', data={'csrf': csrf, 'name': 'Desk lamp', 'category': 'Office', 'price': '22.00', 'cost': '9.00', 'reorder_level': '3'}).status_code == 302
    assert client.post('/products/1/adjust', data={'csrf': csrf, 'change': '-2', 'reason': 'Damaged'}).status_code == 302
    client.post('/products/1/adjust', data={'csrf': csrf, 'change': '-9', 'reason': 'Count correction'})
    with sqlite3.connect(app.config['DATABASE']) as db:
        assert db.execute('SELECT name,stock,price_cents FROM products').fetchone() == ('Desk lamp', 3, 2200)
        assert db.execute("SELECT change FROM movements WHERE reason='Damaged'").fetchone()[0] == -2
