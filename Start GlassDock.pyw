# Double-click to start (or restart) GlassDock without a console window.
# It imports the dock instead of running its file, so Python keeps a compiled copy (in __pycache__) and doesn't
# compile all of glassdock.py at every start: it starts faster and uses less memory.
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import glassdock

glassdock.main()
