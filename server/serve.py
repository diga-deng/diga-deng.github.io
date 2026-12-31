"""Deployment entry point. Keep collection off until a separate, explicit cutover."""
import os
import app


def application(env, start_response):
    if env.get('PATH_INFO') == '/api/visit' and env.get('REQUEST_METHOD') == 'POST':
        if os.environ.get('ATLAS_ACCEPT_VISITS') != 'yes':
            start_response('503 Service Unavailable', [('Cache-Control', 'no-store'),
                                                       ('Content-Length', '0')])
            return [b'']
    return app.application(env, start_response)
