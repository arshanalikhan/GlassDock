# Double-click to start (or restart) GlassDock without a console window.
import os
import runpy

runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'glassdock.py'), run_name='__main__')
