"""Serve the built private dashboard and its API on the existing backup port."""
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))

if __name__=='__main__':
    import argparse
    import uvicorn
    from fastapi.staticfiles import StaticFiles
    parser=argparse.ArgumentParser()
    parser.add_argument('--port',type=int,default=3081)
    parser.add_argument('--api-only',action='store_true')
    parser.add_argument('--logfile',type=Path)
    options=parser.parse_args()
    if options.logfile:
        options.logfile.parent.mkdir(parents=True,exist_ok=True)
        sys.stdout=sys.stderr=options.logfile.open('a',encoding='utf-8',buffering=1)
    from api.main import app
    if not options.api_only:
        app.mount('/',StaticFiles(directory=ROOT/'web/dist',html=True))
    uvicorn.run(app,host='127.0.0.1',port=options.port,lifespan='on' if options.api_only else 'off')
