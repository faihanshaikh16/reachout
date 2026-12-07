"""The one place that names the database driver (SQLCipher: encrypted SQLite).

Its exception classes are NOT the ones in the standard ``sqlite3`` module, so every ``except`` on a database error
must use the names from here.
"""

import sqlcipher3.dbapi2 as driver

connect = driver.connect
Row = driver.Row
Error = driver.Error
IntegrityError = driver.IntegrityError
OperationalError = driver.OperationalError
DatabaseError = driver.DatabaseError
Connection = driver.Connection

__all__ = ["driver", "connect", "Row", "Error", "IntegrityError", "OperationalError", "DatabaseError", "Connection"]
