import atexit
import json
import re
import sqlite3

from werkzeug.wrappers import Request, Response
from werkzeug.routing import Map, Rule
from werkzeug.exceptions import HTTPException, NotFound

class PostgisSource(object):
    """Reads road details from curvature's PostGIS database."""

    def __init__(self, database):
        # Imported here so that psycopg2 needn't be installed to use SQLite.
        import psycopg2
        import psycopg2.extras
        self.cursor_factory = psycopg2.extras.RealDictCursor
        self.db = psycopg2.connect(database)
        atexit.register(self.db.close)

    def get(self, id):
        sql = "SELECT id, id_hash, name, curvature, paved, length FROM curvature_segments WHERE id_hash = %s"
        cur = self.db.cursor(cursor_factory=self.cursor_factory)
        cur.execute(sql, (id,))
        segment = cur.fetchone()
        if segment is None:
            return None

        sql = "SELECT id, name, curvature, length, h.tag_value AS highway, s.tag_value AS surface, sm.tag_value AS smoothness, m.tag_value AS maxspeed, min_lon, max_lon, min_lat, max_lat FROM segment_ways JOIN tags h ON fk_highway = h.tag_id JOIN tags s ON fk_surface = s.tag_id LEFT JOIN tags sm ON fk_smoothness = sm.tag_id LEFT JOIN tags m ON fk_maxspeed = m.tag_id WHERE fk_segment = %s ORDER BY position ASC"
        cur = self.db.cursor(cursor_factory=self.cursor_factory)
        cur.execute(sql, (segment['id'],))
        segment['ways'] = cur.fetchall()
        return segment


class SqliteSource(object):
    """Reads road details from an SQLite file with one table,

        roads (id_hash BLOB PRIMARY KEY, road TEXT)

    in which road is a JSON array of ROAD_FIELDS' values and then the road's
    ways, each an array of WAY_FIELDS' values."""

    ROAD_FIELDS = ('id', 'name', 'curvature', 'paved', 'length')
    WAY_FIELDS = ('id', 'name', 'curvature', 'length', 'highway', 'surface',
                  'smoothness', 'maxspeed', 'min_lon', 'max_lon', 'min_lat', 'max_lat')

    def __init__(self, path):
        self.uri = 'file:{}?mode=ro&immutable=1'.format(path)

    def get(self, id):
        if not re.fullmatch('[0-9a-f]{40}', id):
            return None
        # Opened for each request, so that when the file is replaced the
        # next request reads the new one.
        db = sqlite3.connect(self.uri, uri=True)
        try:
            row = db.execute('SELECT road FROM roads WHERE id_hash = ?', (bytes.fromhex(id),)).fetchone()
        finally:
            db.close()
        if row is None:
            return None
        *values, ways = json.loads(row[0])
        segment = dict(zip(self.ROAD_FIELDS, values), id_hash=id)
        segment['ways'] = [dict(zip(self.WAY_FIELDS, way)) for way in ways]
        return segment


class Cdetails(object):

    def __init__(self, config):
        if 'sqlite' in config:
            self.source = SqliteSource(config['sqlite'])
        else:
            self.source = PostgisSource(config['database'])
        if 'CORS_allow_origin' in config:
            self.CORS_allow_origin = config['CORS_allow_origin']
        else:
            self.CORS_allow_origin = None;

        self.url_map = Map([
            Rule('/<id>.json', endpoint='segment'),
        ])

    def dispatch_request(self, request):
        adapter = self.url_map.bind_to_environ(request.environ)
        try:
            endpoint, values = adapter.match()
            return getattr(self, 'on_' + endpoint)(request, **values)
        except HTTPException as e:
            return e

    def wsgi_app(self, environ, start_response):
        request = Request(environ)
        response = self.dispatch_request(request)
        return response(environ, start_response)

    def __call__(self, environ, start_response):
        return self.wsgi_app(environ, start_response)

    def on_segment(self, request, id):
        segment = self.source.get(id)
        if segment is None:
            raise NotFound('unknown id')

        response = Response(json.dumps(segment))
        response.headers["Content-Type"] = "application/json; charset=utf-8"
        if self.CORS_allow_origin:
            response.headers["Access-Control-Allow-Origin"] = self.CORS_allow_origin
            response.headers["Access-Control-Allow-Headers"] = "X-Requested-With"  # noqa
        return response

def create_app(config):
    app = Cdetails(config)
    # if with_static:
    #     app.wsgi_app = SharedDataMiddleware(app.wsgi_app, {
    #         '/static':  os.path.join(os.path.dirname(__file__), 'static')
    #     })
    return app

if __name__ == '__main__':
    from werkzeug.serving import run_simple
    app = create_app()
    run_simple('127.0.0.1', 4580, app, use_debugger=True, use_reloader=True)
