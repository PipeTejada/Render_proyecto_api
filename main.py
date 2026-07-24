from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pymongo import MongoClient
from bson import ObjectId
from bson.errors import InvalidId
from datetime import datetime
import os

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"]
)


# client = MongoClient(MONGO_URI)
client = MongoClient("mongodb://ISIS2304A12202619:BfU5RB3Gskvm@157.253.236.88:8087/")

db = client["dannalpes"]

ESTADOS_VALIDOS = [
    "limpia",
    "sucia",
    "con_danos",
    "desordenada",
    "requiere_mantenimiento_urgente"
]


def serializar_reporte(doc: dict) -> dict:
    """Convierte el ObjectId de Mongo a string para poder serializar a JSON."""
    doc["_id"] = str(doc["_id"])
    return doc


def obtener_object_id(reporte_id: str) -> ObjectId:
    try:
        return ObjectId(reporte_id)
    except InvalidId:
        raise HTTPException(status_code=400, detail="reporte_id inválido")


@app.get("/")
def inicio():
    return {"estado": "API funcionando correctamente"}


# ------------------------------------------------------------------
# RF1 - Crear reporte
# El personal de servicio solo puede crear un reporte si tiene un
# servicio activo asignado a la habitación (esa validación de estado
# del servicio vive en Oracle/APEX; aquí solo se valida que no exista
# ya un reporte para ese mismo servicio, regla que también protege el
# índice único servicio_id en Mongo).
# ------------------------------------------------------------------
@app.post('/habitaciones/{habitacion_id}/reportes')
def post_reporte(habitacion_id: int, datos: dict):
    requeridos = ["servicio_id", "personal_id", "estado_encontrado", "prioridad", "descripcion"]
    faltantes = [campo for campo in requeridos if campo not in datos]
    if faltantes:
        raise HTTPException(status_code=400, detail=f"Faltan campos obligatorios: {faltantes}")

    if datos["estado_encontrado"] not in ESTADOS_VALIDOS:
        raise HTTPException(status_code=400, detail=f"estado_encontrado debe ser uno de {ESTADOS_VALIDOS}")

    if not (1 <= int(datos["prioridad"]) <= 5):
        raise HTTPException(status_code=400, detail="prioridad debe estar entre 1 y 5")

    if db.reportes.find_one({"servicio_id": datos["servicio_id"]}):
        raise HTTPException(status_code=409, detail="Ya existe un reporte para este servicio")

    datos["habitacion_id"] = habitacion_id
    datos["fecha_creacion"] = datetime.now().isoformat()
    datos["critico"] = False
    resultado = db.reportes.insert_one(datos)
    return {"mensaje": "Reporte creado", "reporte_id": str(resultado.inserted_id)}


# ------------------------------------------------------------------
# RF2 - Editar reporte
# Solo permite editar estado_encontrado, prioridad y descripcion.
# La restricción "mientras el servicio no esté completado" se valida
# en Oracle/APEX antes de invocar este endpoint, ya que el estado del
# servicio no vive en esta base documental.
# ------------------------------------------------------------------
@app.put('/reportes/{reporte_id}')
def put_reporte(reporte_id: str, datos: dict):
    _id = obtener_object_id(reporte_id)
    campos_editables = {}

    if "estado_encontrado" in datos:
        if datos["estado_encontrado"] not in ESTADOS_VALIDOS:
            raise HTTPException(status_code=400, detail=f"estado_encontrado debe ser uno de {ESTADOS_VALIDOS}")
        campos_editables["estado_encontrado"] = datos["estado_encontrado"]

    if "prioridad" in datos:
        if not (1 <= int(datos["prioridad"]) <= 5):
            raise HTTPException(status_code=400, detail="prioridad debe estar entre 1 y 5")
        campos_editables["prioridad"] = datos["prioridad"]

    if "descripcion" in datos:
        campos_editables["descripcion"] = datos["descripcion"]

    if not campos_editables:
        raise HTTPException(
            status_code=400,
            detail="No se enviaron campos editables (estado_encontrado, prioridad, descripcion)"
        )

    campos_editables["fecha_edicion"] = datetime.now().isoformat()
    resultado = db.reportes.update_one({"_id": _id}, {"$set": campos_editables})
    if resultado.matched_count == 0:
        raise HTTPException(status_code=404, detail="Reporte no encontrado")
    return {"mensaje": "Reporte actualizado"}


# ------------------------------------------------------------------
# RF3 - Eliminar reporte propio (personal de servicio)
# RF8 - Eliminar reporte (administrador)
# Ambos requerimientos terminan en la misma operación de borrado;
# quién puede invocarla (el técnico dueño vs. un administrador) se
# controla con la autenticación/roles de APEX, no en esta API.
# ------------------------------------------------------------------
@app.delete('/reportes/{reporte_id}')
def delete_reporte(reporte_id: str):
    _id = obtener_object_id(reporte_id)
    resultado = db.reportes.delete_one({"_id": _id})
    if resultado.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Reporte no encontrado")
    return {"mensaje": "Reporte eliminado"}


# ------------------------------------------------------------------
# RF4 - Consultar historial de reportes de una habitación
# Ordenado por fecha (más reciente primero) y paginado.
# ------------------------------------------------------------------
@app.get('/habitaciones/{habitacion_id}/reportes')
def get_reportes_habitacion(habitacion_id: int, pagina: int = 1, tamano_pagina: int = 20):
    salto = (pagina - 1) * tamano_pagina
    cursor = (
        db.reportes.find({"habitacion_id": habitacion_id})
        .sort("fecha_creacion", -1)
        .skip(salto)
        .limit(tamano_pagina)
    )
    return [serializar_reporte(doc) for doc in cursor]


# ------------------------------------------------------------------
# RF5 - Marcar reporte como crítico
# ------------------------------------------------------------------
@app.patch('/reportes/{reporte_id}/critico')
def marcar_critico(reporte_id: str):
    _id = obtener_object_id(reporte_id)
    resultado = db.reportes.update_one({"_id": _id}, {"$set": {"critico": True}})
    if resultado.matched_count == 0:
        raise HTTPException(status_code=404, detail="Reporte no encontrado")
    return {"mensaje": "Reporte marcado como crítico"}


# ------------------------------------------------------------------
# RF6 - Consultar historial de reportes propios del técnico
# Ordenable por fecha o por habitación.
# ------------------------------------------------------------------
@app.get('/personal/{personal_id}/reportes')
def get_reportes_personal(personal_id: int, orden_por: str = "fecha"):
    campo_orden = "fecha_creacion" if orden_por == "fecha" else "habitacion_id"
    cursor = db.reportes.find({"personal_id": personal_id}).sort(campo_orden, -1)
    return [serializar_reporte(doc) for doc in cursor]


# ------------------------------------------------------------------
# RF7 - Agregar/editar observación de administrador
# A lo sumo una observación vigente por reporte (se sobrescribe si ya
# existía), tal como quedó modelado en el esquema embebido.
# ------------------------------------------------------------------
@app.put('/reportes/{reporte_id}/observacion')
def put_observacion(reporte_id: str, datos: dict):
    _id = obtener_object_id(reporte_id)
    if not datos.get("texto") or "admin_id" not in datos:
        raise HTTPException(status_code=400, detail="Se requieren los campos 'texto' y 'admin_id'")

    observacion = {
        "texto": datos["texto"],
        "admin_id": datos["admin_id"],
        "fecha": datetime.now().isoformat()
    }
    resultado = db.reportes.update_one({"_id": _id}, {"$set": {"observacion_admin": observacion}})
    if resultado.matched_count == 0:
        raise HTTPException(status_code=404, detail="Reporte no encontrado")
    return {"mensaje": "Observación registrada"}


# ------------------------------------------------------------------
# RF9 - Cierre de reporte con conformidad
# Si el administrador marca inconformidad, la observación de cierre
# es obligatoria. Esta regla ya está en el esquema de validación de
# Mongo (oneOf); se valida también aquí para dar un mensaje de error
# claro antes de llegar a la base de datos.
# ------------------------------------------------------------------
@app.put('/reportes/{reporte_id}/cierre')
def put_cierre(reporte_id: str, datos: dict):
    _id = obtener_object_id(reporte_id)
    if "conforme" not in datos or "admin_id" not in datos:
        raise HTTPException(status_code=400, detail="Se requieren los campos 'conforme' y 'admin_id'")

    if datos["conforme"] is False and not datos.get("observacion_cierre"):
        raise HTTPException(status_code=400, detail="Debe incluir 'observacion_cierre' cuando conforme es false")

    cierre = {
        "conforme": datos["conforme"],
        "admin_id": datos["admin_id"],
        "fecha": datetime.now().isoformat()
    }
    if "observacion_cierre" in datos:
        cierre["observacion_cierre"] = datos["observacion_cierre"]

    resultado = db.reportes.update_one({"_id": _id}, {"$set": {"cierre": cierre}})
    if resultado.matched_count == 0:
        raise HTTPException(status_code=404, detail="Reporte no encontrado")
    return {"mensaje": "Cierre registrado"}