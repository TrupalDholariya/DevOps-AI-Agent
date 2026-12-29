"""Run inside db-reader against the local ShopKart demo only."""
import os

import psycopg


def test_reader_cannot_write() -> None:
    with psycopg.connect(host="db", dbname="shop", user="shop_evidence",
                         password=os.environ["SHOP_READ_PASSWORD"], connect_timeout=3,
                         autocommit=True) as db:
        assert db.execute("SHOW transaction_read_only").fetchone() == ("on",)
        for statement, error in [
            ("DELETE FROM public.products WHERE false", psycopg.errors.ReadOnlySqlTransaction),
            ("UPDATE public.products SET cents=0 WHERE false", psycopg.errors.InsufficientPrivilege),
            ("DELETE FROM public.products WHERE false", psycopg.errors.InsufficientPrivilege),
            ("INSERT INTO public.products(id,name,cents) SELECT 0,'probe',0 WHERE false",
             psycopg.errors.InsufficientPrivilege),
            ("CREATE TABLE public.evidence_probe(id int)", psycopg.errors.InsufficientPrivilege),
        ]:
            try:
                with db.transaction(force_rollback=True):
                    if error is psycopg.errors.InsufficientPrivilege:
                        db.execute("SET TRANSACTION READ WRITE")
                    db.execute(statement)
            except error as exc:
                print(statement.split()[0], "refused", exc.sqlstate)
            else:
                raise AssertionError("reader unexpectedly allowed " + statement.split()[0])


if __name__ == "__main__":
    test_reader_cannot_write()
