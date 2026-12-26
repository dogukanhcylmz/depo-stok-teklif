"""Ana veri okuma senaryoları (salt-okunur; transaction gerekmez)."""
from app.db import engine
from app.domain.company import Company
from app.repositories import catalog as repo
from app.services.errors import NotFound


def list_warehouses(company: Company) -> list[dict]:
    with engine.connect() as conn:
        return repo.list_warehouses(conn, company.id)


def get_warehouse(company: Company, warehouse_id: str) -> dict:
    """Tek depo. Yoksa ya da başka şirketinse NotFound (şirket ayrımı: varlığı bile sızdırılmaz)."""
    with engine.connect() as conn:
        warehouse = repo.get_warehouse(conn, company.id, warehouse_id)
    if warehouse is None:
        raise NotFound("Depo bulunamadı", warehouseId=warehouse_id)
    return warehouse


def list_products(company: Company) -> list[dict]:
    with engine.connect() as conn:
        return repo.list_products(conn, company.id)


def list_customers(company: Company) -> list[dict]:
    with engine.connect() as conn:
        return repo.list_customers(conn, company.id)
