"""Read-only lookups in the LOLCLI SQL Server; dates are clinic local time."""
from contextlib import closing
from datetime import datetime

import pymssql

from ...shared.config import settings


class LookupUnavailable(Exception):
    pass


def configured() -> bool:
    return all((settings.lolcli_host, settings.lolcli_database, settings.lolcli_user,
                settings.lolcli_password))


def _query(sql: str, params: tuple, timeout: int) -> list[dict]:
    if not configured():
        raise LookupUnavailable()
    try:
        with closing(pymssql.connect(server=settings.lolcli_host, database=settings.lolcli_database,
                                     user=settings.lolcli_user, password=settings.lolcli_password,
                                     login_timeout=4, timeout=timeout, autocommit=True)) as db:
            with closing(db.cursor(as_dict=True)) as cur:
                cur.execute(sql, params)
                return cur.fetchall()
    except pymssql.Error:
        raise LookupUnavailable() from None


def appointments(dni: str) -> list[dict]:
    if not settings.lolcli_dni_type:
        raise LookupUnavailable()
    rows = _query("""
        SELECT s.sisent AS site, c.citdat AS appointment_date,
               CASE c.statte WHEN 'S' THEN 'Atendido' WHEN 'N' THEN 'Pendiente'
                   ELSE 'Por confirmar' END AS status
        FROM dbo.citas c LEFT JOIN dbo.sistema s ON s.siscod = c.siscod
        WHERE c.estado = 'S' AND EXISTS (
            SELECT 1 FROM dbo.pacientes p
            WHERE p.pachis COLLATE DATABASE_DEFAULT = c.pachis COLLATE DATABASE_DEFAULT
              AND p.pacdoc = %s AND p.tidcod = %s)
        ORDER BY c.citdat DESC, c.invnum DESC
    """, (dni, settings.lolcli_dni_type), timeout=6)
    return [{'site': (row['site'] or '').strip(), 'date': row['appointment_date'],
             'status': row['status']} for row in rows]


def recent_visits(since: datetime) -> list[dict]:
    """Active appointments from `since` on (local time), with the phones of the patient.

    `attended`: the hour has passed and the appointment was closed (statte S) or its pre-invoice
    was opened, the "red" rows of the centre's "Últimas citas" window."""
    rows = _query("""
        SELECT c.pachis AS patient, p.pactel AS phone, c.citdat AS at,
               CASE WHEN c.citdat <= GETDATE() AND (c.statte = 'S' OR ISNULL(c.prfnum, 0) > 0)
                    THEN 1 ELSE 0 END AS attended
        FROM dbo.citas c
        JOIN dbo.pacientes p ON p.pachis COLLATE DATABASE_DEFAULT = c.pachis COLLATE DATABASE_DEFAULT
        WHERE c.estado = 'S' AND c.citdat >= %s
    """, (since,), timeout=30)
    return [{'patient': row['patient'], 'phone': row['phone'] or '', 'at': row['at'],
             'attended': bool(row['attended'])} for row in rows]
