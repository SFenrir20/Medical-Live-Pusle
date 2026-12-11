"""Read-only lookup in the LOLCLI SQL Server; dates are clinic local time."""
from contextlib import closing

import pymssql

from ...shared.config import settings


class LookupUnavailable(Exception):
    pass


def appointments(dni: str) -> list[dict]:
    if not all((settings.lolcli_host, settings.lolcli_database, settings.lolcli_user,
                settings.lolcli_password, settings.lolcli_dni_type)):
        raise LookupUnavailable()
    try:
        with closing(pymssql.connect(server=settings.lolcli_host, database=settings.lolcli_database,
                                     user=settings.lolcli_user, password=settings.lolcli_password,
                                     login_timeout=4, timeout=6, autocommit=True)) as db:
            with closing(db.cursor(as_dict=True)) as cur:
                cur.execute("""
                    SELECT s.sisent AS site, c.citdat AS appointment_date,
                           CASE c.statte WHEN 'S' THEN 'Atendido' WHEN 'N' THEN 'Pendiente'
                               ELSE 'Por confirmar' END AS status
                    FROM dbo.citas c LEFT JOIN dbo.sistema s ON s.siscod = c.siscod
                    WHERE c.estado = 'S' AND EXISTS (
                        SELECT 1 FROM dbo.pacientes p
                        WHERE p.pachis COLLATE DATABASE_DEFAULT = c.pachis COLLATE DATABASE_DEFAULT
                          AND p.pacdoc = %s AND p.tidcod = %s)
                    ORDER BY c.citdat DESC, c.invnum DESC
                """, (dni, settings.lolcli_dni_type))
                return [{'site': (row['site'] or '').strip(), 'date': row['appointment_date'],
                         'status': row['status']} for row in cur.fetchall()]
    except pymssql.Error:
        raise LookupUnavailable() from None
