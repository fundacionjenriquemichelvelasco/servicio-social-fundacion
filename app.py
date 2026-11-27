import datetime
import io
import random
import re
import unicodedata
import zipfile
import requests
import streamlit as st
from supabase import create_client, Client

# -------------------------------------------------------------
# 1. CONEXIÓN SEGURA CON SUPABASE
# -------------------------------------------------------------
SUPABASE_URL = st.secrets.get("SUPABASE_URL")
SUPABASE_KEY = st.secrets.get("SUPABASE_KEY")

if not SUPABASE_URL or not SUPABASE_KEY:
    st.error("⚠️ Falta la configuración de SUPABASE_URL o SUPABASE_KEY en `.streamlit/secrets.toml`.")
    st.stop()

@st.cache_resource
def init_supabase() -> Client:
    return create_client(SUPABASE_URL, SUPABASE_KEY)

supabase = init_supabase()

def limpiar_texto(texto: str) -> str:
    """Elimina acentos y caracteres especiales para rutas de archivos y nombres."""
    if not texto:
        return "##"
    nfkd_form = unicodedata.normalize('NFKD', texto)
    texto_sin_acentos = "".join([c for c in nfkd_form if not unicodedata.combining(c)])
    return re.sub(r'[^a-zA-Z0-9_\-]', '_', texto_sin_acentos)

def calcular_horas_presenciales(check_in_dt, check_out_dt):
    """
    Calcula horas presenciales con redondeo por minutos y multiplicador x2.
    - Minutos 0-19: Redondea hacia abajo.
    - Minutos 20-39: Horas exactas acumuladas.
    - Minutos 40-59: Redondea hacia arriba.
    - Si pasan más de 8 horas sin check-out: Cancela (devuelve 0).
    """
    diferencia = check_out_dt - check_in_dt
    total_segundos = diferencia.total_seconds()
    
    # Regla: Si pasaron más de 8 horas (28,800 segundos), se cancela la asistencia
    if total_segundos > 28800 or total_segundos < 0:
        return 0, True  # (0 horas, cancelado=True)

    horas_enteras = int(total_segundos // 3600)
    minutos_restantes = int((total_segundos % 3600) // 60)

    if minutos_restantes < 20:
        horas_redondeadas = horas_enteras
    elif minutos_restantes >= 40:
        horas_redondeadas = horas_enteras + 1
    else:
        horas_redondeadas = horas_enteras

    # Multiplicador x2
    horas_finales = horas_redondeadas * 2
    return horas_finales, False

def calcular_y_actualizar_horas(id_servicio: int, grupo_semestre: str):
    """Calcula automáticamente las horas acumuladas por asistencias y tareas entregadas."""
    try:
        # 1. Sumar horas de asistencias válidas (Completadas)
        res_asist = supabase.table("asistencias").select("horas_otorgadas").eq("id_servicio", id_servicio).eq("estado", "COMPLETADA").execute()
        total_asistencias = sum(a.get("horas_otorgadas", 0) for a in res_asist.data) if res_asist.data else 0

        # 2. Sumar únicamente la última entrega por cada tarea (id_entregable)
        res_inv = supabase.table("investigaciones").select("id_entregable, horas_ganadas").eq("id_servicio", id_servicio).execute()
        
        total_tareas = 0
        if res_inv.data:
            tareas_map = {}
            for item in res_inv.data:
                id_ent = item.get("id_entregable")
                if id_ent:
                    tareas_map[id_ent] = item.get("horas_ganadas", 0)
            
            total_tareas = sum(tareas_map.values())

        total_acumulado = total_asistencias + total_tareas

        # Guardar en la base de datos el total exacto
        supabase.table("servicio_social").update({"horas_acumuladas": total_acumulado}).eq("id_servicio", id_servicio).execute()

    except Exception as e:
        print(f"Error al recalcular horas: {e}")

# -------------------------------------------------------------
# CONFIGURACIÓN DE PÁGINA
# -------------------------------------------------------------
st.set_page_config(page_title="Gestión de Servicio Social", page_icon="🎓", layout="wide")

if "usuario_rol" not in st.session_state:
    st.session_state["usuario_rol"] = None
if "usuario_datos" not in st.session_state:
    st.session_state["usuario_datos"] = None

# =============================================================
# 2. LOGIN Y REGISTRO
# =============================================================
if st.session_state["usuario_rol"] is None:
    st.title("🎓 Servicio Social - Portal de Acceso")
    
    tab_login, tab_registro = st.tabs(["Iniciar Sesión", "Registro de Nuevos Estudiantes"])

    with tab_login:
        st.subheader("Ingreso al Sistema")
        
        tipo_usuario = st.radio("Selecciona tu rol:", ["Estudiante (Matrícula)", "Administradora (Correo)"], horizontal=True)

        if tipo_usuario == "Estudiante (Matrícula)":
            usuario_input = st.text_input("Ingresa tu Matrícula")
            if st.button("Entrar como Estudiante"):
                if usuario_input.strip():
                    res_al = supabase.table("alumnos").select("*").eq("matricula", usuario_input.strip()).execute()
                    if res_al.data:
                        st.session_state["usuario_rol"] = "estudiante"
                        st.session_state["usuario_datos"] = res_al.data[0]
                        st.success(f"Bienvenido/a {res_al.data[0]['nombre']}")
                        st.rerun()
                    else:
                        st.error("Matrícula no encontrada.")

        else:
            st.info("Ingresa tus credenciales administrativas para iniciar sesión.")
            with st.form("admin_login_form"):
                email_admin = st.text_input("Correo electrónico de la Administradora")
                password_admin = st.text_input("Contraseña", type="password")
                submit_admin = st.form_submit_button("Iniciar Sesión")

            if submit_admin:
                if not email_admin.strip() or not password_admin.strip():
                    st.warning("Por favor, ingresa correo y contraseña.")
                else:
                    try:
                        res = supabase.auth.sign_in_with_password({
                            "email": email_admin.strip(),
                            "password": password_admin.strip()
                        })
                        if res.user:
                            st.session_state["usuario_rol"] = "admin"
                            st.session_state["usuario_datos"] = {"nombre": "Administradora", "email": email_admin.strip()}
                            st.success("¡Sesión iniciada correctamente!")
                            st.rerun()
                    except Exception:
                        st.error("Credenciales incorrectas.")

    with tab_registro:
        st.subheader("Registro Inicial de Alumnos")
        grupos_data = []
        try:
            res_grp = supabase.table("grupos").select("*").eq("estado_grupo", "En Proceso").order("nombre_grupo").execute()
            if res_grp.data:
                grupos_data = res_grp.data
        except Exception:
            grupos_data = []

        if not grupos_data:
            st.warning("⚠️ No hay grupos activos registrados por la administración.")
        else:
            mapa_grupos = {g["nombre_grupo"]: g for g in grupos_data}
            
            # 1. El estudiante elige primero el grupo disponible
            grupo_auto = st.selectbox("1. Selecciona tu Periodo / Grupo Escolar*", list(mapa_grupos.keys()))
            info_grupo = mapa_grupos[grupo_auto]

            tipo_p = info_grupo.get("tipo_periodo") or "Semestre"
            f_ini_g = info_grupo.get("fecha_inicio") or "Por definir"
            f_fin_g = info_grupo.get("fecha_fin") or "Por definir"
            
            st.info(f"📌 **Periodo {tipo_p}** | Vigencia del servicio: **{f_ini_g}** al **{f_fin_g}**")

            # 2. Cargar únicamente las modalidades que la administradora habilitó para este grupo
            opciones_raw = info_grupo.get("opciones_permitidas") or ""
            lista_modalidades = [op.strip() for op in opciones_raw.split(",") if op.strip()]
            if not lista_modalidades:
                lista_modalidades = ["Semestral Presencial (1 visita de 4 hrs a la semana)"]

            modalidad_sel = st.selectbox("2. Elige tu modalidad de asistencia disponible*", lista_modalidades)

            dias_opciones = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes"]
            horarios_elegidos = []

            if "Virtual" not in modalidad_sel:
                st.write("**3. Selecciona tus días y rangos de horario (Instalaciones: Lunes a Viernes de 09:00 a 17:00 hrs):**")
                dias_sel = st.multiselect("Días de asistencia*", dias_opciones)
                
                for dia in dias_sel:
                    c_d1, c_d2, c_d3 = st.columns([1, 1, 1])
                    with c_d1:
                        st.markdown(f"**📌 {dia}**")
                    with c_d2:
                        h_ini = st.time_input(f"Entrada ({dia})", value=datetime.time(9, 0), key=f"reg_ini_{dia}")
                    with c_d3:
                        hrs_default = 4 if "4 hrs" in modalidad_sel else 2
                        h_fin_default = datetime.time(min(17, 9 + hrs_default), 0)
                        h_fin = st.time_input(f"Salida ({dia})", value=h_fin_default, key=f"reg_fin_{dia}")
                    horarios_elegidos.append((dia, h_ini, h_fin))

            with st.form("form_registro", clear_on_submit=True):
                st.write("**4. Datos Personales y FODA:**")
                col1, col2 = st.columns(2)
                with col1:
                    matricula = st.text_input("Matrícula / Código escolar*")
                    nombre = st.text_input("Nombre completo*")
                    contacto = st.text_input("Teléfono de contacto*")
                with col2:
                    correo = st.text_input("Correo electrónico*")
                    carrera = st.text_input("Carrera / Licenciatura*")
                    archivo_foda = st.file_uploader("Subir FODA (Solo PDF)*", type=["pdf"])

                enviado = st.form_submit_button("Completar Registro y Guardar Horario")

            if enviado:
                hora_apertura = datetime.time(9, 0)
                hora_cierre = datetime.time(17, 0)

                if not matricula or not nombre or not contacto or not correo or not carrera or archivo_foda is None:
                    st.error("Por favor completa todos los campos obligatorios (*).")
                elif "Virtual" not in modalidad_sel and not horarios_elegidos:
                    st.error("Por favor selecciona al menos un día y horario de asistencia.")
                elif any(h_fin <= h_ini for _, h_ini, h_fin in horarios_elegidos):
                    st.error("La hora de salida debe ser posterior a la hora de entrada en todos los días seleccionados.")
                elif any(h_ini < hora_apertura or h_fin > hora_cierre for _, h_ini, h_fin in horarios_elegidos):
                    st.error("⚠️ Las instalaciones solo abren de 09:00 a 17:00 hrs (9:00 AM a 5:00 PM). Ajusta tu horario dentro de ese rango.")
                else:
                    try:
                        mat_limpia = limpiar_texto(matricula.strip())
                        grp_limpio = limpiar_texto(grupo_auto)
                        ruta_foda = f"expedientes/{grp_limpio}/{mat_limpia}/foda/{mat_limpia}_foda.pdf"
                        
                        supabase.storage.from_("fodas").upload(
                            path=ruta_foda,
                            file=archivo_foda.getvalue(),
                            file_options={"content-type": "application/pdf", "upsert": "true"}
                        )
                        url_foda = supabase.storage.from_("fodas").get_public_url(ruta_foda)

                        res_alumno = supabase.table("alumnos").upsert({
                            "matricula": matricula.strip(),
                            "nombre": nombre.strip(),
                            "contacto": contacto.strip(),
                            "correo": correo.strip(),
                            "carrera": carrera.strip()
                        }, on_conflict="matricula").execute()

                        id_alumno = res_alumno.data[0]["id_alumno"]

                        res_serv = supabase.table("servicio_social").insert({
                            "id_alumno": id_alumno,
                            "periodo": grupo_auto,
                            "anio": datetime.datetime.now().year,
                            "grupo_semestre": grupo_auto,
                            "url_foda": url_foda,
                            "horas_acumuladas": 0,
                            "estado": "En Proceso"
                        }).execute()

                        id_servicio_nuevo = res_serv.data[0]["id_servicio"]

                        if "Virtual" in modalidad_sel:
                            supabase.table("horarios_servicio").insert({
                                "id_servicio": id_servicio_nuevo,
                                "id_alumno": id_alumno,
                                "modalidad": modalidad_sel,
                                "dia_semana": "Virtual",
                                "hora_inicio": "00:00:00",
                                "hora_fin": "00:00:00"
                            }).execute()
                        else:
                            for dia, h_ini, h_fin in horarios_elegidos:
                                supabase.table("horarios_servicio").insert({
                                    "id_servicio": id_servicio_nuevo,
                                    "id_alumno": id_alumno,
                                    "modalidad": modalidad_sel,
                                    "dia_semana": dia,
                                    "hora_inicio": h_ini.strftime("%H:%M:%S"),
                                    "hora_fin": h_fin.strftime("%H:%M:%S")
                                }).execute()

                        st.success("✅ Registro y horario guardados exitosamente.")
                    except Exception as e:
                        st.error(f"Error durante el registro: {e}")

# =============================================================
# 3. INTERFAZ DE ESTUDIANTES
# =============================================================
elif st.session_state["usuario_rol"] == "estudiante":
    alumno = st.session_state["usuario_datos"]
    st.sidebar.write(f"**Estudiante:** {alumno['nombre']}")
    st.sidebar.write(f"**Matrícula:** {alumno['matricula']}")
    if st.sidebar.button("Cerrar Sesión"):
        st.session_state["usuario_rol"] = None
        st.rerun()

    st.title("🎓 Portal del Estudiante")
    tab_e1, tab_e2 = st.tabs(["Registro de Asistencia (Check-in / Out)", "Entregar Tareas / Investigaciones"])

    with tab_e1:
        st.subheader("Asistencia Presencial (Multiplicador x2 por tiempo)")

        res_ss = supabase.table("servicio_social").select("id_servicio, grupo_semestre").eq("id_alumno", alumno["id_alumno"]).order("id_servicio", desc=True).execute()
        if not res_ss.data:
            st.error("No estás inscrito en ningún grupo activo.")
        else:
            id_servicio = res_ss.data[0]["id_servicio"]
            grupo_semestre = res_ss.data[0]["grupo_semestre"]

            res_activa = supabase.table("asistencias").select("*").eq("id_alumno", alumno["id_alumno"]).eq("estado", "ACTIVA").execute()
            asistencia_pendiente = None
            
            if res_activa.data:
                for item_asist in res_activa.data:
                    if item_asist.get("check_in_at"):
                        asistencia_pendiente = item_asist
                        break

            if asistencia_pendiente and asistencia_pendiente.get("check_in_at"):
                try:
                    str_checkin = str(asistencia_pendiente["check_in_at"]).replace("Z", "+00:00")
                    check_in_dt = datetime.datetime.fromisoformat(str_checkin)
                    ahora_utc = datetime.datetime.now(datetime.timezone.utc)
                    
                    if (ahora_utc - check_in_dt).total_seconds() > 28800: # 8 horas
                        supabase.table("asistencias").update({"estado": "CANCELADA_EXCESO_TIEMPO", "horas_otorgadas": 0}).eq("id_asistencia", asistencia_pendiente["id_asistencia"]).execute()
                        st.warning("⚠️ Tu sesión de Check-in anterior sobrepasó las 8 horas sin marcar salida y fue cancelada. Inicia una nueva sesión.")
                        asistencia_pendiente = None
                except Exception:
                    asistencia_pendiente = None

            if not asistencia_pendiente:
                st.info("📌 **Paso 1: Check-in (Entrada)**. Pide el código de 10 minutos a la administradora para iniciar tu jornada.")
                with st.form("form_checkin", clear_on_submit=True):
                    codigo_in = st.text_input("Código de Asistencia (Válido por 10 min)")
                    foto_in = st.camera_input("Foto de Check-in")
                    btn_in = st.form_submit_button("Registrar ENTRADA")

                if btn_in:
                    if not codigo_in or foto_in is None:
                        st.error("Ingresa el código y toma la foto de entrada.")
                    else:
                        ahora_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
                        res_cod = supabase.table("codigos_asistencia").select("*").eq("codigo", codigo_in.strip()).gte("expira_at", ahora_iso).execute()

                        if not res_cod.data:
                            st.error("El código es incorrecto o ya ha expirado (duración: 10 min). Solicita uno nuevo.")
                        else:
                            mat_limpia = limpiar_texto(alumno["matricula"])
                            grp_limpio = limpiar_texto(grupo_semestre)
                            str_fecha = datetime.date.today().strftime("%Y%m%d_%H%M%S")

                            ruta_in = f"expedientes/{grp_limpio}/{mat_limpia}/asistencias/{str_fecha}_checkin.jpg"
                            supabase.storage.from_("investigaciones").upload(
                                path=ruta_in,
                                file=foto_in.getvalue(),
                                file_options={"content-type": "image/jpeg", "upsert": "true"}
                            )
                            url_in = supabase.storage.from_("investigaciones").get_public_url(ruta_in)

                            supabase.table("asistencias").insert({
                                "id_alumno": alumno["id_alumno"],
                                "id_servicio": id_servicio,
                                "fecha": str(datetime.date.today()),
                                "url_foto": url_in,
                                "check_in_at": ahora_iso,
                                "estado": "ACTIVA"
                            }).execute()

                            st.success("🟢 Check-in registrado correctamente. Trabaja tus horas y al terminar registra tu Check-out.")
                            st.rerun()

            else:
                check_in_hora = datetime.datetime.fromisoformat(asistencia_pendiente["check_in_at"].replace("Z", "+00:00")).strftime("%H:%M hrs")
                st.success(f"🟢 **Check-in activo registrado a las {check_in_hora}**. Al terminar tus labores, pide el código vigente de 10 min para marcar tu salida.")
                
                with st.form("form_checkout", clear_on_submit=True):
                    codigo_out = st.text_input("Código de Salida (Válido por 10 min)")
                    foto_out = st.camera_input("Foto de Check-out (Salida)")
                    btn_out = st.form_submit_button("Registrar SALIDA")

                if btn_out:
                    if not codigo_out or foto_out is None:
                        st.error("Ingresa el código vigente y toma la foto de salida.")
                    else:
                        ahora_utc = datetime.datetime.now(datetime.timezone.utc)
                        ahora_iso = ahora_utc.isoformat()
                        res_cod = supabase.table("codigos_asistencia").select("*").eq("codigo", codigo_out.strip()).gte("expira_at", ahora_iso).execute()

                        if not res_cod.data:
                            st.error("El código es incorrecto o ha expirado. Pide un nuevo código a la administradora.")
                        else:
                            mat_limpia = limpiar_texto(alumno["matricula"])
                            grp_limpio = limpiar_texto(grupo_semestre)
                            str_fecha = datetime.date.today().strftime("%Y%m%d_%H%M%S")

                            ruta_out = f"expedientes/{grp_limpio}/{mat_limpia}/asistencias/{str_fecha}_checkout.jpg"
                            supabase.storage.from_("investigaciones").upload(
                                path=ruta_out,
                                file=foto_out.getvalue(),
                                file_options={"content-type": "image/jpeg", "upsert": "true"}
                            )
                            url_out = supabase.storage.from_("investigaciones").get_public_url(ruta_out)

                            check_in_dt = datetime.datetime.fromisoformat(asistencia_pendiente["check_in_at"].replace("Z", "+00:00"))
                            horas_ganadas, cancelado = calcular_horas_presenciales(check_in_dt, ahora_utc)

                            if cancelado:
                                supabase.table("asistencias").update({"estado": "CANCELADA_EXCESO_TIEMPO", "horas_otorgadas": 0}).eq("id_asistencia", asistencia_pendiente["id_asistencia"]).execute()
                                st.error("❌ Pasaron más de 8 horas desde la entrada. La jornada fue cancelada automáticamente.")
                            else:
                                supabase.table("asistencias").update({
                                    "foto_salida": url_out,
                                    "check_out_at": ahora_iso,
                                    "horas_otorgadas": horas_ganadas,
                                    "estado": "COMPLETADA"
                                }).eq("id_asistencia", asistencia_pendiente["id_asistencia"]).execute()

                                calcular_y_actualizar_horas(id_servicio, grupo_semestre)
                                st.balloons()
                                st.success(f"🎉 ¡Check-out registrado! Se te han asignado **{horas_ganadas} horas** a tu expediente (multiplicador x2 aplicado).")
                            st.rerun()

    with tab_e2:
        st.subheader("Entregables e Investigaciones")
        
        # Mostrar el aviso de confirmación verde si se acaba de enviar una tarea
        if "mensaje_exito_entrega" in st.session_state:
            st.success(st.session_state["mensaje_exito_entrega"])
            del st.session_state["mensaje_exito_entrega"]

        try:
            res_ss = supabase.table("servicio_social").select("id_servicio, grupo_semestre").eq("id_alumno", alumno["id_alumno"]).order("id_servicio", desc=True).execute()
            if res_ss.data:
                id_servicio = res_ss.data[0]["id_servicio"]
                grupo_actual = res_ss.data[0]["grupo_semestre"]

                res_cat = supabase.table("catalogo_entregables").select("*").eq("grupo_semestre", grupo_actual).eq("activo", True).execute()
                if not res_cat.data:
                    st.info("No hay tareas asignadas para tu grupo.")
                else:
                    mapa_tareas = {f"#{item['id_entregable']} - {item['nombre_entregable']} ({item['horas_valor']} hrs base)": item for item in res_cat.data}
                    tarea_sel_key = st.selectbox("Selecciona la Tarea a entregar:", list(mapa_tareas.keys()))
                    tarea_obj = mapa_tareas[tarea_sel_key]

                    st.write(f"**Instrucciones:** {tarea_obj.get('descripcion', 'Sin instrucciones.')}")
                    if tarea_obj.get("url_pdf_instrucciones"):
                        st.markdown(f"📄 **Guía de la tarea:** [Descargar PDF Guía]({tarea_obj['url_pdf_instrucciones']})")

                    # Cálculo dinámico de penalización por entrega tardía
                    horas_base = int(tarea_obj['horas_valor'])
                    horas_a_otorgar = horas_base
                    fecha_limite_str = tarea_obj.get("fecha_limite")
                    
                    st.markdown("---")
                    if fecha_limite_str:
                        try:
                            limite_dt = datetime.datetime.fromisoformat(fecha_limite_str.replace("Z", "+00:00"))
                            if limite_dt.tzinfo is None:
                                limite_dt = limite_dt.replace(tzinfo=datetime.timezone.utc)
                            
                            ahora_dt = datetime.datetime.now(datetime.timezone.utc)
                            st.write(f"📅 **Fecha límite oficial:** {limite_dt.strftime('%d/%m/%Y a las %H:%M hrs')}")

                            if ahora_dt > limite_dt:
                                retraso_segundos = (ahora_dt - limite_dt).total_seconds()
                                dias_atraso = retraso_segundos / 86400.0

                                if dias_atraso <= 1.0: # Hasta 1 día de retraso (24 hrs)
                                    horas_a_otorgar = max(0, horas_base - 2)
                                    st.warning(f"⚠️ **Entrega con retraso (Menos de 24 hrs):** Se aplican -2 horas de penalización. Esta entrega valdrá **{horas_a_otorgar} hrs**.")
                                elif dias_atraso <= 2.0: # Hasta 2 días de retraso (48 hrs)
                                    horas_a_otorgar = int(horas_base * 0.5)
                                    st.warning(f"⚠️ **Entrega con 2 días de retraso:** Vale la mitad de los puntos. Esta entrega valdrá **{horas_a_otorgar} hrs**.")
                                else: # Más de 2 días (>48 hrs)
                                    horas_a_otorgar = 0
                                    st.error("❌ **Entrega con más de 2 días de retraso:** Puedes subir tu tarea para revisión de evidencia, pero otorgará **0 horas**.")
                            else:
                                st.info(f"✅ **Entrega a tiempo:** Esta tarea otorgará **{horas_a_otorgar} hrs** completas.")
                        except Exception:
                            st.warning(f"Fecha límite registrada: {fecha_limite_str}")

                    # Permite adjuntar múltiples archivos PDF
                    archivos_tarea = st.file_uploader(
                        "Adjuntar archivo(s) PDF de tu respuesta (Puedes subir 2 o más archivos)", 
                        type=["pdf"], 
                        accept_multiple_files=True
                    )

                    if st.button("Enviar Tarea"):
                        if not archivos_tarea:
                            st.error("Adjunta al menos un archivo PDF para entregar tu tarea.")
                        else:
                            try:
                                mat_limpia = limpiar_texto(alumno["matricula"])
                                grp_limpio = limpiar_texto(grupo_actual)
                                nom_tarea_limpia = limpiar_texto(tarea_obj['nombre_entregable'])

                                # Limpiar entregas anteriores de esta tarea
                                supabase.table("investigaciones").delete().eq("id_servicio", id_servicio).eq("id_entregable", tarea_obj['id_entregable']).execute()

                                urls_subidas = []
                                for idx, archivo in enumerate(archivos_tarea, start=1):
                                    suffix = f"_parte{idx}" if len(archivos_tarea) > 1 else ""
                                    ruta_tarea = f"expedientes/{grp_limpio}/{mat_limpia}/entregables/{tarea_obj['id_entregable']}_{nom_tarea_limpia}{suffix}.pdf"
                                    
                                    supabase.storage.from_("investigaciones").upload(
                                        path=ruta_tarea,
                                        file=archivo.getvalue(),
                                        file_options={"content-type": "application/pdf", "upsert": "true"}
                                    )
                                    url_doc = supabase.storage.from_("investigaciones").get_public_url(ruta_tarea)
                                    urls_subidas.append(url_doc)

                                url_final = ", ".join(urls_subidas)

                                supabase.table("investigaciones").insert({
                                    "id_alumno": alumno["id_alumno"],
                                    "id_servicio": id_servicio,
                                    "id_entregable": tarea_obj['id_entregable'],
                                    "titulo_entrega": tarea_obj['nombre_entregable'],
                                    "url_pdf": url_final,
                                    "horas_ganadas": horas_a_otorgar
                                }).execute()

                                calcular_y_actualizar_horas(id_servicio, grupo_actual)
                                
                                st.session_state["mensaje_exito_entrega"] = f"🎉 ¡La tarea '{tarea_obj['nombre_entregable']}' ({len(archivos_tarea)} archivo(s)) se ha entregado exitosamente! Se asignaron {horas_a_otorgar} hrs a tu expediente."
                                st.rerun()

                            except Exception as e_upload:
                                st.error(f"Error al subir los archivos: {e_upload}")
        except Exception as e:
            st.error(f"Error al cargar módulo de entregables: {e}")

# =============================================================
# 4. PANEL EXCLUSIVO DE LA ADMINISTRADORA
# =============================================================
elif st.session_state["usuario_rol"] == "admin":
    st.sidebar.title("Administradora")
    if st.sidebar.button("Cerrar Sesión"):
        st.session_state["usuario_rol"] = None
        st.rerun()

    st.title("Control de Servicio Social")

    grupos_list = []
    try:
        res_g_all = supabase.table("grupos").select("nombre_grupo").order("nombre_grupo").execute()
        if res_g_all.data:
            grupos_list = [g["nombre_grupo"] for g in res_g_all.data]
    except Exception:
        grupos_list = []

    if grupos_list:
        grupo_activo = st.selectbox("Selecciona el Grupo de Trabajo activo:", grupos_list)
    else:
        grupo_activo = None
        st.warning("⚠️ Crea un grupo de trabajo en la pestaña 'Configuración y Grupos'.")

    tab_a1, tab_a2, tab_a3, tab_a4 = st.tabs([
        "Alumnos y Expediente", 
        "Asistencias y Revisiones de Tareas", 
        "📅 Calendario de Horarios",
        "⚙️ Generar Código y Configuración"
    ])

    # ---------------------------------------------------------
    # TAB ADMIN 1: ALUMNOS, MODIFICACIÓN DE ESTADO/HORAS Y ZIP
    # ---------------------------------------------------------
    with tab_a1:
        if grupo_activo:
            st.subheader(f"Estudiantes Registrados - {grupo_activo}")
            res_ss = supabase.table("servicio_social").select(
                "id_servicio, id_alumno, periodo, grupo_semestre, url_foda, horas_acumuladas, estado, alumnos(id_alumno, matricula, nombre, contacto, correo, carrera)"
            ).eq("grupo_semestre", grupo_activo).execute()

            if res_ss.data:
                tabla_alumnos = []
                opciones_alumnos = {}

                for d in res_ss.data:
                    al = d.get("alumnos", {}) or {}
                    mat_al = al.get("matricula", "##")
                    nombre_al = al.get("nombre", "##")
                    label = f"{mat_al} - {nombre_al} ({d['estado']})"
                    opciones_alumnos[label] = d

                    tabla_alumnos.append({
                        "Matrícula": mat_al,
                        "Nombre": nombre_al,
                        "Carrera": al.get("carrera", "##"),
                        "Contacto": al.get("contacto", "##"),
                        "FODA": d.get("url_foda"),
                        "Horas Totales": f"{d['horas_acumuladas']} hrs",
                        "Estado": d["estado"]
                    })

                st.dataframe(
                    tabla_alumnos,
                    column_config={"FODA": st.column_config.LinkColumn("FODA PDF", display_text="📄 Ver PDF")},
                    use_container_width=True
                )

                st.markdown("---")
                col_exp1, col_exp2 = st.columns(2)

                # --- EDICIÓN, ESTADO Y AJUSTE MANUAL DE HORAS ---
                with col_exp1:
                    st.subheader("Editar Datos, Estado u Horas del Estudiante")
                    alumno_sel_edit = st.selectbox("Selecciona Alumno:", list(opciones_alumnos.keys()))
                    reg_edit = opciones_alumnos[alumno_sel_edit]
                    al_data_edit = reg_edit.get("alumnos", {}) or {}

                    with st.expander("Formulario de Edición y Cambio de Estado"):
                        new_nom = st.text_input("Nombre Completo:", value=al_data_edit.get("nombre", "##"))
                        new_mat = st.text_input("Matrícula:", value=al_data_edit.get("matricula", "##"))
                        new_car = st.text_input("Carrera:", value=al_data_edit.get("carrera", "##"))
                        
                        estados_disponibles = ["En Proceso", "Concluido", "Dado de Baja"]
                        idx_est = estados_disponibles.index(reg_edit.get("estado", "En Proceso")) if reg_edit.get("estado") in estados_disponibles else 0
                        new_estado = st.selectbox("Estado del Estudiante:", estados_disponibles, index=idx_est)

                        st.markdown("---")
                        st.write("✏️ **Ajuste Manual de Horas Acumuladas:**")
                        new_horas = st.number_input("Horas Totales del Alumno:", value=int(reg_edit.get("horas_acumuladas", 0)), min_value=0)

                        col_btn1, col_btn2 = st.columns(2)
                        with col_btn1:
                            if st.button("Guardar Cambios y Estado"):
                                supabase.table("alumnos").update({
                                    "nombre": new_nom,
                                    "matricula": new_mat,
                                    "carrera": new_car
                                }).eq("id_alumno", al_data_edit["id_alumno"]).execute()

                                supabase.table("servicio_social").update({
                                    "horas_acumuladas": new_horas,
                                    "estado": new_estado
                                }).eq("id_servicio", reg_edit["id_servicio"]).execute()

                                st.success("Datos y estado del estudiante actualizados.")
                                st.rerun()
                        
                        with col_btn2:
                            if st.button("Eliminar Registro Definitivo"):
                                supabase.table("servicio_social").delete().eq("id_servicio", reg_edit["id_servicio"]).execute()
                                supabase.table("alumnos").delete().eq("id_alumno", al_data_edit["id_alumno"]).execute()
                                st.success("Registro borrado completamente.")
                                st.rerun()

                # --- DESCARGA ZIP INCLUYENDO DADOS DE BAJA Y MÚLTIPLES ENTREGAS ---
                with col_exp2:
                    st.subheader("Descargar Expedientes ZIP")
                    st.write("Genera el paquete con **todos** los estudiantes (incluye dados de baja y marcas `##` si faltan datos).")

                    if st.button("Generar Archivo ZIP Completo de Evidencias"):
                        with st.spinner("Compilando registros y carpetas completas..."):
                            zip_buffer = io.BytesIO()

                            with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
                                for reg in res_ss.data:
                                    al_info = reg.get("alumnos", {}) or {}
                                    mat = limpiar_texto(al_info.get("matricula") or "##")
                                    nom = limpiar_texto(al_info.get("nombre") or "##")
                                    estado_al = reg.get("estado", "En Proceso")
                                    id_serv = reg["id_servicio"]

                                    tag_estado = " [DADO_DE_BAJA]" if estado_al == "Dado de Baja" else ""
                                    carpeta_estudiante = f"{mat}_{nom}{tag_estado}"

                                    info_txt = f"MATRICULA: {al_info.get('matricula') or '##'}\n"
                                    info_txt += f"NOMBRE: {al_info.get('nombre') or '##'}\n"
                                    info_txt += f"CARRERA: {al_info.get('carrera') or '##'}\n"
                                    info_txt += f"ESTADO REGISTRADO: {estado_al}\n"
                                    info_txt += f"HORAS ACUMULADAS: {reg.get('horas_acumuladas', 0)} hrs\n"
                                    info_txt += f"EXPEDIENTE FODA: {reg.get('url_foda') or '##'}\n"

                                    zip_file.writestr(f"{carpeta_estudiante}/INFORMACION_ESTUDIANTE.txt", info_txt)

                                    res_fotos = supabase.table("asistencias").select("fecha, url_foto").eq("id_servicio", id_serv).execute()
                                    if res_fotos.data:
                                        for idx, f in enumerate(res_fotos.data):
                                            url_f = f.get("url_foto")
                                            if url_f:
                                                try:
                                                    resp = requests.get(url_f)
                                                    if resp.status_code == 200:
                                                        fecha_f = f.get("fecha", f"checkin_{idx}")
                                                        nom_foto = f"{fecha_f}_{mat}_checkin.jpg"
                                                        ruta_en_zip = f"{carpeta_estudiante}/Asistencias_CheckIn/{nom_foto}"
                                                        zip_file.writestr(ruta_en_zip, resp.content)
                                                except Exception:
                                                    pass
                                    else:
                                        zip_file.writestr(f"{carpeta_estudiante}/Asistencias_CheckIn/SIN_ASISTENCIAS.txt", "## SIN REGISTRO DE ASISTENCIAS ##")

                                    res_tareas = supabase.table("investigaciones").select("titulo_entrega, url_pdf").eq("id_servicio", id_serv).execute()
                                    if res_tareas.data:
                                        for t in res_tareas.data:
                                            urls_pdf_str = t.get("url_pdf") or ""
                                            lista_urls = [u.strip() for u in urls_pdf_str.split(",") if u.strip()]
                                            nom_t = limpiar_texto(t.get("titulo_entrega") or "##")

                                            for idx_u, url_individual in enumerate(lista_urls, start=1):
                                                try:
                                                    resp = requests.get(url_individual)
                                                    if resp.status_code == 200:
                                                        sufijo_zip = f"_parte{idx_u}" if len(lista_urls) > 1 else ""
                                                        ruta_en_zip = f"{carpeta_estudiante}/Tareas/{nom_t}{sufijo_zip}.pdf"
                                                        zip_file.writestr(ruta_en_zip, resp.content)
                                                except Exception:
                                                    pass
                                    else:
                                        zip_file.writestr(f"{carpeta_estudiante}/Tareas/SIN_TAREAS.txt", "## SIN ENTREGABLES REGISTRADOS ##")

                            zip_buffer.seek(0)
                            st.download_button(
                                label="Descargar Evidencias ZIP Oficial",
                                data=zip_buffer,
                                file_name=f"Evidencias_Oficiales_{limpiar_texto(grupo_activo)}.zip",
                                mime="application/zip"
                            )

    # ---------------------------------------------------------
    # TAB ADMIN 2: REVISIÓN DE ASISTENCIAS Y TAREAS
    # ---------------------------------------------------------
    with tab_a2:
        if grupo_activo:
            st.subheader(f"Asistencias y Tareas - {grupo_activo}")
            sub_tab1, sub_tab2 = st.tabs(["Registro de Check-in / Out del Día", "Revisión de Tareas"])

            with sub_tab1:
                hoy_str = str(datetime.date.today())
                st.write("### Evidencias de Asistencia Presencial Capturadas Hoy")

                res_asist_fotos = supabase.table("asistencias").select(
                    "fecha, url_foto, foto_salida, horas_otorgadas, estado, alumnos(matricula, nombre)"
                ).eq("fecha", hoy_str).order("id_asistencia", desc=True).execute()

                if res_asist_fotos.data:
                    cols = st.columns(3)
                    for idx, item in enumerate(res_asist_fotos.data):
                        al_data = item.get("alumnos", {}) or {}
                        with cols[idx % 3]:
                            st.caption(f"**{al_data.get('nombre')}** ({item['estado']}) - {item.get('horas_otorgadas', 0)} hrs ganadas")
                            c1, c2 = st.columns(2)
                            with c1:
                                if item.get("url_foto"):
                                    st.image(item["url_foto"], caption="Check-in", use_container_width=True)
                            with c2:
                                if item.get("foto_salida"):
                                    st.image(item["foto_salida"], caption="Check-out", use_container_width=True)
                else:
                    st.info("No hay registros de asistencia presencial capturados el día de hoy.")

            with sub_tab2:
                st.write("### Consultar Tareas Entregadas por Estudiantes")
                res_cat_t = supabase.table("catalogo_entregables").select("id_entregable, nombre_entregable").eq("grupo_semestre", grupo_activo).execute()
                
                if not res_cat_t.data:
                    st.info("No se han publicado tareas para este grupo.")
                else:
                    mapa_tareas_rev = {f"#{t['id_entregable']} - {t['nombre_entregable']}": t for t in res_cat_t.data}
                    tarea_filtro_key = st.selectbox("Selecciona la tarea a revisar:", list(mapa_tareas_rev.keys()))
                    tarea_filtro_obj = mapa_tareas_rev[tarea_filtro_key]

                    res_entregas = supabase.table("investigaciones").select(
                        "created_at, url_pdf, horas_ganadas, alumnos(matricula, nombre)"
                    ).eq("id_entregable", tarea_filtro_obj["id_entregable"]).execute()

                    if res_entregas.data:
                        for ent in res_entregas.data:
                            al_info = ent.get("alumnos", {}) or {}
                            st.markdown(f"**👨‍🎓 {al_info.get('nombre', '##')}** (`{al_info.get('matricula', '##')}`)")
                            st.caption(f"📅 Fecha de Entrega: {ent.get('created_at', '')[:10]} | ⏱️ Horas asignadas: **{ent.get('horas_ganadas', 0)} hrs**")

                            urls_pdf_str = ent.get("url_pdf") or ""
                            lista_urls = [u.strip() for u in urls_pdf_str.split(",") if u.strip()]

                            if lista_urls:
                                cols_pdf = st.columns(len(lista_urls))
                                for idx_u, url_ind in enumerate(lista_urls, start=1):
                                    with cols_pdf[idx_u - 1]:
                                        lbl = f"📄 Abrir PDF (Parte {idx_u})" if len(lista_urls) > 1 else "📄 Abrir Documento PDF"
                                        st.markdown(f"[{lbl}]({url_ind})")
                            else:
                                st.write("⚠️ Sin archivo disponible.")

                            st.divider()
                    else:
                        st.warning("Ningún alumno ha subido respuesta para esta tarea aún.")
    # ---------------------------------------------------------
    # TAB ADMIN 3: CALENDARIO SEMANAL DE HORARIOS
    # ---------------------------------------------------------
    with tab_a3:
        if grupo_activo:
            st.subheader(f"📅 Agenda Semanal de Instalaciones - {grupo_activo}")
            st.write("Visualiza qué estudiantes asisten cada día y modifica horarios si te reportan un cambio repentino.")

            # Obtener todos los horarios vinculados al grupo activo
            res_horarios = supabase.table("horarios_servicio").select(
                "id_horario, id_servicio, id_alumno, modalidad, dia_semana, hora_inicio, hora_fin, alumnos(matricula, nombre), servicio_social!inner(grupo_semestre, estado)"
            ).eq("servicio_social.grupo_semestre", grupo_activo).execute()

            dias_semana_cols = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes"]
            
            # Filtrar solo alumnos activos ("En Proceso") para el calendario operativo
            registros_activos = [
                h for h in (res_horarios.data or [])
                if (h.get("servicio_social") or {}).get("estado") == "En Proceso"
            ]

            # --- VISTA TIPO GOOGLE CALENDAR (COLUMNAS POR DÍA) ---
            cols_cal = st.columns(len(dias_semana_cols))
            for idx, dia_nombre in enumerate(dias_semana_cols):
                with cols_cal[idx]:
                    st.markdown(f"### {dia_nombre}")
                    eventos_dia = [h for h in registros_activos if h.get("dia_semana") == dia_nombre]
                    # Ordenar cronológicamente por hora de entrada
                    eventos_dia.sort(key=lambda x: x.get("hora_inicio", "00:00"))

                    if not eventos_dia:
                        st.caption("Sin visitas programadas")
                    else:
                        for ev in eventos_dia:
                            al_ev = ev.get("alumnos") or {}
                            h_ini_str = str(ev.get("hora_inicio", ""))[:5]
                            h_fin_str = str(ev.get("hora_fin", ""))[:5]
                            st.info(f"🕒 **{h_ini_str} - {h_fin_str}**\n\n👤 {al_ev.get('nombre', '##')}\n\n`{al_ev.get('matricula', '')}`")

            # Mostrar también quiénes están en Modalidad Virtual
            virtuales = [h for h in registros_activos if h.get("dia_semana") == "Virtual"]
            if virtuales:
                st.markdown("---")
                st.write("💻 **Estudiantes en Modalidad Virtual (Sin visita fija):**")
                for v in virtuales:
                    al_v = v.get("alumnos") or {}
                    st.write(f"- **{al_v.get('nombre')}** (`{al_v.get('matricula')}`) — {v.get('modalidad')}")

            # --- EDITOR DE HORARIOS POR CAMBIO REPENTINO ---
            st.markdown("---")
            st.subheader("✏️ Reprogramar Horario de un Estudiante (Cambios Repentinos)")
            
            res_al_grp = supabase.table("servicio_social").select(
                "id_servicio, id_alumno, estado, alumnos(id_alumno, matricula, nombre)"
            ).eq("grupo_semestre", grupo_activo).eq("estado", "En Proceso").execute()

            if res_al_grp.data:
                mapa_al_hor = {
                    f"{(a.get('alumnos') or {}).get('matricula')} - {(a.get('alumnos') or {}).get('nombre')}": a
                    for a in res_al_grp.data
                }
                al_hor_sel = st.selectbox("Selecciona el estudiante a modificar:", list(mapa_al_hor.keys()), key="sel_edit_hor")
                obj_al_hor = mapa_al_hor[al_hor_sel]

                nuevos_dias = st.multiselect("Nuevos días asignados:", dias_semana_cols, key="ms_edit_dias")
                nueva_mod = st.selectbox(
                    "Modalidad:",
                    [
                        "Semestral Presencial (1 visita de 4 hrs a la semana)",
                        "Semestral Presencial (2 visitas de 2 hrs a la semana)",
                        "Intensivo Verano / Invierno (Varios días / horas)",
                        "Modalidad Virtual (Sin visita presencial fija)"
                    ],
                    key="sb_edit_mod"
                )

                nuevos_bloques = []
                if "Virtual" not in nueva_mod:
                    for d_ed in nuevos_dias:
                        ce1, ce2, ce3 = st.columns(3)
                        with ce1:
                            st.write(f"**{d_ed}**")
                        with ce2:
                            hi_ed = st.time_input(f"Entrada ({d_ed})", value=datetime.time(9, 0), key=f"ed_ini_{d_ed}")
                        with ce3:
                            hf_ed = st.time_input(f"Salida ({d_ed})", value=datetime.time(13, 0), key=f"ed_fin_{d_ed}")
                        nuevos_bloques.append((d_ed, hi_ed, hf_ed))

                if st.button("💾 Actualizar Horario del Estudiante"):
                    hora_apertura = datetime.time(9, 0)
                    hora_cierre = datetime.time(17, 0)

                    if "Virtual" not in nueva_mod and not nuevos_bloques:
                        st.error("Selecciona al menos un día de asistencia.")
                    elif any(hf <= hi for _, hi, hf in nuevos_bloques):
                        st.error("La hora de salida debe ser posterior a la de entrada.")
                    elif any(hi < hora_apertura or hf > hora_cierre for _, hi, hf in nuevos_bloques):
                        st.error("⚠️ El horario debe estar entre las 09:00 y las 17:00 hrs.")
                    else:
                        # Borrar horario anterior del servicio y guardar el nuevo
                        supabase.table("horarios_servicio").delete().eq("id_servicio", obj_al_hor["id_servicio"]).execute()

                        if "Virtual" in nueva_mod:
                            supabase.table("horarios_servicio").insert({
                                "id_servicio": obj_al_hor["id_servicio"],
                                "id_alumno": obj_al_hor["id_alumno"],
                                "modalidad": nueva_mod,
                                "dia_semana": "Virtual",
                                "hora_inicio": "00:00:00",
                                "hora_fin": "00:00:00"
                            }).execute()
                        else:
                            for d_ed, hi_ed, hf_ed in nuevos_bloques:
                                supabase.table("horarios_servicio").insert({
                                    "id_servicio": obj_al_hor["id_servicio"],
                                    "id_alumno": obj_al_hor["id_alumno"],
                                    "modalidad": nueva_mod,
                                    "dia_semana": d_ed,
                                    "hora_inicio": hi_ed.strftime("%H:%M:%S"),
                                    "hora_fin": hf_ed.strftime("%H:%M:%S")
                                }).execute()

                        st.success("✅ Horario actualizado en el calendario.")
                        st.rerun()
    # ---------------------------------------------------------
    # TAB ADMIN 4: GENERADOR DE CÓDIGO DE 10 MIN Y TAREAS
    # ---------------------------------------------------------
    with tab_a4:
        st.subheader("🔑 Generador de Código de 10 Minutos y Tareas")
        
        st.markdown("### ⏱️ Código de Asistencia Dinámico (Expira en 10 minutos)")
        
        col_c1, col_c2 = st.columns([2, 1])
        with col_c1:
            ahora_utc = datetime.datetime.now(datetime.timezone.utc)
            res_cod_act = supabase.table("codigos_asistencia").select("*").gte("expira_at", ahora_utc.isoformat()).order("id_codigo", desc=True).execute()

            if res_cod_act.data:
                codigo_vigente = res_cod_act.data[0]
                exp_dt = datetime.datetime.fromisoformat(codigo_vigente["expira_at"].replace("Z", "+00:00"))
                min_restantes = max(0, int((exp_dt - ahora_utc).total_seconds() // 60))
                
                st.metric("Código Activo:", codigo_vigente["codigo"], help=f"Expira en {min_restantes} min")
                st.info(f"⏳ **Válido por los próximos {min_restantes} minutos** (Expira a las {exp_dt.strftime('%H:%M:%S')} UTC). Proporciónalo a los alumnos para Check-in o Check-out.")
            else:
                st.warning("No hay ningún código activo en este momento.")

        with col_c2:
            st.write("")
            if st.button("🔑 Generar Código de 10 Minutos"):
                try:
                    nuevo_num = str(random.randint(1000, 9999))
                    expira_dt = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=10)

                    supabase.table("codigos_asistencia").insert({
                        "codigo": nuevo_num,
                        "expira_at": expira_dt.isoformat()
                    }).execute()

                    st.success(f"¡Nuevo código generado: **{nuevo_num}**!")
                    st.rerun()
                except Exception as e_cod:
                    st.error(f"Error al guardar el código en la base de datos: {e_cod}")

        st.markdown("---")

        col_g1, col_g2 = st.columns(2)
        
        with col_g1:
            st.write("### Configurar y Crear Nuevo Grupo")
            
            TODAS_MODALIDADES = [
                "Semestral Presencial (1 visita de 4 hrs a la semana)",
                "Semestral Presencial (2 visitas de 2 hrs a la semana)",
                "Intensivo Verano / Invierno (Varios días / horas)",
                "Modalidad Virtual (Sin visita presencial fija)"
            ]

            nuevo_grp = st.text_input("Nombre del Grupo (Ej. Verano 2027 o Semestre 2027-1)")
            tipo_periodo_nuevo = st.selectbox("Tipo de Periodo:", ["Semestre", "Verano", "Invierno"])
            
            c_fg1, c_fg2 = st.columns(2)
            with c_fg1:
                f_ini_grp = st.date_input("Fecha de inicio del servicio", value=datetime.date.today())
            with c_fg2:
                f_fin_grp = st.date_input("Fecha de fin del servicio", value=datetime.date.today() + datetime.timedelta(days=120))

            # Sugerencia automática según el tipo de periodo elegido
            default_mods = (
                TODAS_MODALIDADES[:2] if tipo_periodo_nuevo == "Semestre" 
                else TODAS_MODALIDADES[2:]
            )
            mods_habilitadas = st.multiselect(
                "Opciones de horario disponibles para los alumnos:",
                TODAS_MODALIDADES,
                default=default_mods
            )

            if st.button("Crear Grupo con esta Configuración"):
                if not nuevo_grp.strip():
                    st.error("Escribe un nombre para el grupo.")
                elif not mods_habilitadas:
                    st.error("Selecciona al menos una opción de modalidad para los alumnos.")
                elif f_fin_grp <= f_ini_grp:
                    st.error("La fecha de fin debe ser posterior a la fecha de inicio.")
                else:
                    supabase.table("grupos").insert({
                        "nombre_grupo": nuevo_grp.strip(),
                        "estado_grupo": "En Proceso",
                        "tipo_periodo": tipo_periodo_nuevo,
                        "fecha_inicio": str(f_ini_grp),
                        "fecha_fin": str(f_fin_grp),
                        "opciones_permitidas": ", ".join(mods_habilitadas)
                    }).execute()
                    st.success(f"Grupo '{nuevo_grp.strip()}' ({tipo_periodo_nuevo}) creado correctamente.")
                    st.rerun()

            if grupo_activo:
                st.markdown("---")
                with st.expander(f"✏️ Editar Configuración de '{grupo_activo}'"):
                    res_g_act = supabase.table("grupos").select("*").eq("nombre_grupo", grupo_activo).execute()
                    if res_g_act.data:
                        g_act_obj = res_g_act.data[0]
                        tipos_p = ["Semestre", "Verano", "Invierno"]
                        idx_tp = tipos_p.index(g_act_obj.get("tipo_periodo")) if g_act_obj.get("tipo_periodo") in tipos_p else 0
                        
                        ed_tipo_p = st.selectbox("Tipo de Periodo:", tipos_p, index=idx_tp, key="ed_tp_grp")
                        
                        f_i_prev = datetime.date.fromisoformat(g_act_obj["fecha_inicio"]) if g_act_obj.get("fecha_inicio") else datetime.date.today()
                        f_f_prev = datetime.date.fromisoformat(g_act_obj["fecha_fin"]) if g_act_obj.get("fecha_fin") else datetime.date.today() + datetime.timedelta(days=120)
                        
                        ed_f_ini = st.date_input("Fecha inicio:", value=f_i_prev, key="ed_fi_grp")
                        ed_f_fin = st.date_input("Fecha fin:", value=f_f_prev, key="ed_ff_grp")
                        
                        prev_mods = [m.strip() for m in (g_act_obj.get("opciones_permitidas") or "").split(",") if m.strip() in TODAS_MODALIDADES]
                        ed_mods = st.multiselect("Modalidades permitidas:", TODAS_MODALIDADES, default=prev_mods or TODAS_MODALIDADES[:2], key="ed_mods_grp")

                        if st.button("Guardar Cambios del Grupo"):
                            supabase.table("grupos").update({
                                "tipo_periodo": ed_tipo_p,
                                "fecha_inicio": str(ed_f_ini),
                                "fecha_fin": str(ed_f_fin),
                                "opciones_permitidas": ", ".join(ed_mods)
                            }).eq("nombre_grupo", grupo_activo).execute()
                            st.success("Configuración del grupo actualizada.")
                            st.rerun()

                if st.button("Marcar Grupo Completo como Concluido"):
                    supabase.table("servicio_social").update({"estado": "Concluido"}).eq("grupo_semestre", grupo_activo).execute()
                    supabase.table("grupos").update({"estado_grupo": "Concluido"}).eq("nombre_grupo", grupo_activo).execute()
                    st.success(f"El grupo '{grupo_activo}' ha sido marcado como Concluido.")
                    st.rerun()

        with col_g2:
            st.write("### Gestión y Edición de Tareas")
            if grupo_activo:
                accion_tarea = st.radio("Acción de Tareas:", ["➕ Crear Nueva Tarea", "✏️ Editar/Eliminar Tarea"], horizontal=True)

                if accion_tarea == "➕ Crear Nueva Tarea":
                    if "mensaje_exito_crear_tarea" in st.session_state:
                        st.success(st.session_state["mensaje_exito_crear_tarea"])
                        del st.session_state["mensaje_exito_crear_tarea"]

                    nom_tarea = st.text_input("Nombre de la Tarea")
                    hrs_tarea = st.number_input("Horas Base que Otorga", min_value=1, value=10)
                    desc_tarea = st.text_area("Instrucciones de la tarea")
                    
                    pdf_instruccion = st.file_uploader("Adjuntar PDF con instrucciones/guía (Opcional)", type=["pdf"])

                    c_f, c_h = st.columns(2)
                    with c_f:
                        f_limite = st.date_input("Fecha límite", value=datetime.date.today() + datetime.timedelta(days=7))
                    with c_h:
                        h_limite = st.time_input("Hora límite", value=datetime.time(23, 59))

                    if st.button("Asignar Tarea al Grupo"):
                        if not nom_tarea.strip():
                            st.error("Ingresa un nombre para la tarea.")
                        else:
                            try:
                                url_pdf_guia = None
                                if pdf_instruccion is not None:
                                    nom_guia_limpio = limpiar_texto(nom_tarea)
                                    ruta_guia = f"guias_tareas/{limpiar_texto(grupo_activo)}/{nom_guia_limpio}_guia.pdf"
                                    supabase.storage.from_("investigaciones").upload(
                                        path=ruta_guia,
                                        file=pdf_instruccion.getvalue(),
                                        file_options={"content-type": "application/pdf", "upsert": "true"}
                                    )
                                    url_pdf_guia = supabase.storage.from_("investigaciones").get_public_url(ruta_guia)

                                dt_combinado = datetime.datetime.combine(f_limite, h_limite)
                                iso_limite = dt_combinado.isoformat()

                                supabase.table("catalogo_entregables").insert({
                                    "grupo_semestre": grupo_activo,
                                    "nombre_entregable": nom_tarea.strip(),
                                    "horas_valor": int(hrs_tarea),
                                    "descripcion": desc_tarea.strip(),
                                    "url_pdf_instrucciones": url_pdf_guia,
                                    "fecha_limite": iso_limite,
                                    "activo": True
                                }).execute()

                                st.session_state["mensaje_exito_crear_tarea"] = f"🎉 ¡La tarea '{nom_tarea.strip()}' se ha publicado exitosamente en el grupo '{grupo_activo}'!"
                                st.rerun()

                            except Exception as e_crear:
                                st.error(f"Error al publicar la tarea: {e_crear}")

                else:
                    res_cat_edit = supabase.table("catalogo_entregables").select("*").eq("grupo_semestre", grupo_activo).execute()
                    if not res_cat_edit.data:
                        st.info("No hay tareas creadas en este grupo para modificar.")
                    else:
                        mapa_edit = {f"#{t['id_entregable']} - {t['nombre_entregable']}": t for t in res_cat_edit.data}
                        tarea_edit_key = st.selectbox("Selecciona la tarea a gestionar:", list(mapa_edit.keys()))
                        tarea_edit_obj = mapa_edit[tarea_edit_key]

                        f_previa = datetime.date.today() + datetime.timedelta(days=7)
                        h_previa = datetime.time(23, 59)
                        if tarea_edit_obj.get("fecha_limite"):
                            try:
                                dt_previo = datetime.datetime.fromisoformat(tarea_edit_obj["fecha_limite"].replace("Z", "+00:00"))
                                f_previa = dt_previo.date()
                                h_previa = dt_previo.time()
                            except Exception:
                                pass

                        with st.form("form_edit_tarea"):
                            st.write(f"**Modificar Tarea #{tarea_edit_obj['id_entregable']}**")
                            edit_nom = st.text_input("Nombre de la Tarea:", value=tarea_edit_obj["nombre_entregable"])
                            edit_hrs = st.number_input("Horas que Otorga:", min_value=1, value=int(tarea_edit_obj["horas_valor"]))
                            edit_desc = st.text_area("Instrucciones:", value=tarea_edit_obj.get("descripcion", ""))
                            
                            c_ef, c_eh = st.columns(2)
                            with c_ef:
                                edit_f_limite = st.date_input("Fecha límite:", value=f_previa)
                            with c_eh:
                                edit_h_limite = st.time_input("Hora límite:", value=h_previa)

                            edit_pdf = st.file_uploader("Actualizar/Subir PDF guía (Opcional)", type=["pdf"])

                            c_b1, c_b2 = st.columns(2)
                            with c_b1:
                                btn_guardar_edit = st.form_submit_button("💾 Guardar Cambios")
                            with c_b2:
                                btn_eliminar_tarea = st.form_submit_button("🗑️ Eliminar Tarea")

                        if btn_guardar_edit:
                            url_pdf_edit = tarea_edit_obj.get("url_pdf_instrucciones")
                            if edit_pdf is not None:
                                nom_guia_limpio = limpiar_texto(edit_nom)
                                ruta_guia = f"guias_tareas/{limpiar_texto(grupo_activo)}/{tarea_edit_obj['id_entregable']}_{nom_guia_limpio}_guia.pdf"
                                supabase.storage.from_("investigaciones").upload(
                                    path=ruta_guia,
                                    file=edit_pdf.getvalue(),
                                    file_options={"content-type": "application/pdf", "upsert": "true"}
                                )
                                url_pdf_edit = supabase.storage.from_("investigaciones").get_public_url(ruta_guia)

                            dt_edit_combinado = datetime.datetime.combine(edit_f_limite, edit_h_limite)
                            iso_edit_limite = dt_edit_combinado.isoformat()

                            supabase.table("catalogo_entregables").update({
                                "nombre_entregable": edit_nom.strip(),
                                "horas_valor": int(edit_hrs),
                                "descripcion": edit_desc.strip(),
                                "fecha_limite": iso_edit_limite,
                                "url_pdf_instrucciones": url_pdf_edit
                            }).eq("id_entregable", tarea_edit_obj["id_entregable"]).execute()

                            st.success("✅ Tarea actualizada correctamente con su nueva fecha límite.")
                            st.rerun()

                        if btn_eliminar_tarea:
                            id_ent_borrar = tarea_edit_obj["id_entregable"]
                            supabase.table("investigaciones").delete().eq("id_entregable", id_ent_borrar).execute()
                            supabase.table("catalogo_entregables").delete().eq("id_entregable", id_ent_borrar).execute()

                            res_ss_grp = supabase.table("servicio_social").select("id_servicio, grupo_semestre").eq("grupo_semestre", grupo_activo).execute()
                            if res_ss_grp.data:
                                for item_ss in res_ss_grp.data:
                                    calcular_y_actualizar_horas(item_ss["id_servicio"], grupo_activo)

                            st.success("🗑️ Tarea eliminada y horas recalculadas.")
                            st.rerun()
