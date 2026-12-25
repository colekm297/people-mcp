"""The app checking itself.

Everything here counts a second way. Nothing in this package reads a pre-counted table to check a pre-counted table, and
nothing that counts imports anything from the app: not the code that builds the tables, queries them or defines their groups.
If both sides shared code, they would share the bug. `tests/test_proof.py` fails if such an import ever appears. Only
`plant.py`, which breaks the app on purpose, and `__main__.py`, which runs it, reach into it.

    codes.py    what OPM's codes mean, written out again from OPM's own code lists
    ledger.py   one row per small group of people, straight from the raw monthly files, stored beside the app's tables
    tables.py   layer 1: every cell of every pre-counted table against the ledger, the sums, the jumps, OPM's own totals
    count.py    layer 2: any request turned into a plain spec, counted again from the ledger, cell by cell
    ask.py      what a question asks for, read apart from the query that was run for it
    sql.py      the AI's own SQL, taken apart and counted again
    stamp.py    the seal on a database that passed, and the refusal to open one without it
    words.py    each number in the words, charts, tables and files tied back to its agency, measure, unit and direction
    gate.py     where all of it sits in the app, so no answer leaves without it
    clean.py    fresh questions made from the data, to see that right answers get through
    plant.py    errors put in on purpose, to see whether they are caught
    __main__.py the one command: python -m people_mcp.proof all
"""
