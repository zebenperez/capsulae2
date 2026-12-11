from django.core.files import File
from django.core.files.base import ContentFile
from django.core.paginator import Paginator
#from django.contrib.auth import logout
from django.db.models import Q
from django.db.models.functions import Lower
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import render, redirect, reverse
from django.utils import timezone
from django.template.loader import render_to_string

from datetime import datetime, timedelta
from io import BytesIO
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt

from weasyprint import HTML, CSS

import os, csv

from capsulae2.decorators import group_required
from capsulae2.commons import get_or_none, get_param, show_exc, generate_qr, get_int, set_session
from capsulae2.settings import MEDIA_ROOT, PATIENT_URL, BASE_DIR 
from capsulae2.capsulae_lib import check_user_payment
from capsulae2.email_lib import send_common_email
#from account.models import Company, UserPayment
from account.models import Company
from lopd.models import LOPDConsents
from community.models import Organization, PatientOrg, Procedure, PatientProcedure, PatientProcedureDoc
from django.contrib.auth.models import User
from medication.medication_lib import get_medication
from medication.models import PresentationsPrescriptionsAempsCache as AempsCache
from dispensations.models import Dispensation
from store.models import Invoice
from .models import Pacientes, Paises, Etnia, PatientOrigin, PatientShared
from .spd_models import Pillbox
from .treatment_models import Tratamiento, MedicamentoTratamiento, ComplementoTratamiento
from .evolutionary_models import Evolutionary
from .allergy_models import AlergiasExcipientes, AlergiasPrincipios, Excipientesedo, PrincipiosActivos
from .common_lib import LOPD_LIMIT, PILLBOX_ADVISE, get_config_value, get_account_config_value
from .pharma_lib import get_values_to_interactions_print, get_values_to_summary_print
from .telegram_models import TelegramUserChat


#def check_user_payment(user):
#    now = datetime.now()
#    up = UserPayment.objects.filter(user = user, expire_date__gte = now).first()
#    if up == None:
#        return False
#    return True

@group_required("admins","managers","employee","donor")
def index(request):
#    if  not check_user_payment(request.user):
#        if request.user.is_superuser:
#            return(redirect('/admin/'))
#        else:
#            logout(request)
#        return redirect('pharma-payment-error')
#    if not check_user_payment(request.user):
#        logout(request)
#        return redirect('pharma-payment-error')
    return render(request, "index.html", {})


def index2_context(request):
    """Provide a small, permission-neutral operational snapshot for the new home.

    Access to each destination remains protected by its own view.  The counts
    here are intentionally limited to the current user and active warehouse so
    the dashboard does not widen the data visible elsewhere in the app.
    """
    from agenda.models import Note
    from shifts2.models import Journey
    from store.access import active_store_company
    from store.models import Product, PurchaseDeliveryNote

    today = timezone.localdate()
    company = active_store_company(request)
    try:
        patient_total = get_patients2(request)[1]
    except Exception:
        # Some roles (for example a donor without an assigned company) may
        # enter the home but cannot use the patient worklist.
        patient_total = Pacientes.objects.filter(id_user=request.user).count()

    agenda_today = Note.objects.filter(
        Q(user=request.user) | Q(employees=request.user),
        ini_date__date=today,
    ).distinct().count()

    context = {
        'today': today,
        'patient_total': patient_total,
        'agenda_today': agenda_today,
        'journey_open': Journey.objects.filter(user=request.user, started=True).exists(),
        'active_store_company': company,
        'store_product_total': 0,
        'recent_delivery_notes': 0,
    }
    if company is not None:
        context.update({
            'store_product_total': Product.objects.filter(company=company).count(),
            'recent_delivery_notes': PurchaseDeliveryNote.objects.filter(
                company=company,
                document_date__gte=today - timedelta(days=7),
            ).count(),
        })
    return context


@group_required("admins", "managers", "employee", "donor")
def index2(request):
    return render(request, "index2.html", index2_context(request))

def home(request):
    return render(request, "home.html", {})

def about(request):
    return render(request, "about.html", {})

#def payment_error(request):
#    up = UserPayment.objects.all().order_by('-expire_date').first()
#    return render(request, "error-payments.html", {'payment': up})

'''
    Patients 2
'''
def _patients2_queryset(request):
    comp = Company.get_by_user(request.user)
    name = request.session["s_name"] if "s_name" in request.session else ""
    nif = request.session["s_nif"] if "s_nif" in request.session else ""
    cip = request.session["s_cip"] if "s_cip" in request.session else ""
    lopd = request.session["s_lopd"] if "s_lopd" in request.session else ""

    # A share is recorded against the receiving company's manager (see
    # patient_shared_save).  Include it here so the new patient worklist has
    # the same visibility rules as the original patient search for both a
    # manager and that company's employees.
    full_query = Q(id_user=request.user)
    if comp is not None:
        full_query = Q(id_user__company=comp) | Q(id_user__user_companies=comp)
        if comp.manager_id is not None:
            full_query |= Q(comp_shared__user_id=comp.manager_id)
    if name != "":
        # A full-name search normally contains terms from both fields (for
        # example, "Antonio Villafaina").  Require each entered term to be
        # present in either field, so terms can be supplied in either order.
        for term in name.split():
            full_query &= (Q(nombre__icontains=term) | Q(apellido__icontains=term))
    if nif != "":
        full_query &= Q(**{'nif__icontains': nif})
    if cip != "":
        full_query &= Q(**{'cip__icontains': cip})
    if lopd != "":
        full_query &= Q(**{'lopd__isnull': False}) if lopd == "1" else Q(**{'lopd__isnull': True})
    # A patient may be matched through more than one company relationship or
    # have duplicate historical share records.  The worklist must show it once.
    items = Pacientes.objects.filter(full_query).distinct()
    sort = request.session.get("patients2_sort", "")
    direction = request.session.get("patients2_sort_direction", "asc")

    # Age is derived from the birth date, so its database ordering is inverted:
    # a more recent date of birth means a lower age.
    orderings = {
        "name": [Lower("nombre"), Lower("apellido"), "id"],
        "cip": [Lower("cip"), "id"],
        "age": ["-fecha_nacimiento", "id"],
    }
    if sort in orderings:
        ordering = orderings[sort]
        if direction == "desc":
            ordering = [field.desc() if hasattr(field, "desc") else "-" + field.lstrip("-") for field in ordering]
        items = items.order_by(*ordering)

    return items


def get_patients2(request):
    items = _patients2_queryset(request)
    return items, items.count()

def init_session(request):
    if "b_page" not in request.session:
        request.session["b_page"] = 1
    if "b_rows" not in request.session:
        request.session["b_rows"] = 10

@group_required("admins","managers", "employee")
def patients2_page_rows(request, page=1, rows=10):
    request.session["b_page"] = page
    request.session["b_rows"] = rows
    return redirect("patients2")

@group_required("admins","managers", "employee")
def patients2(request):
    init_session(request)
    sort = request.GET.get("sort")
    direction = request.GET.get("direction")
    if sort in {"name", "cip", "age"} and direction in {"asc", "desc"}:
        request.session["patients2_sort"] = sort
        request.session["patients2_sort_direction"] = direction
        request.session["b_page"] = 1

    items, total_count = get_patients2(request)
    paginator = Paginator(items, get_int(request.session["b_rows"]))
    page_obj = paginator.get_page(request.session["b_page"])
    context = {
        'total_items': total_count, 
        'items': page_obj, 
        'rows': request.session["b_rows"], 
        'page_url': 'patients2-page-rows', 
        'sort': request.session.get("patients2_sort", ""),
        'sort_direction': request.session.get("patients2_sort_direction", "asc"),
    }
    return render(request, "patients2/patients.html", context)

@group_required("admins","managers", "employee")
def patients2_search(request):
    set_session(request, "s_name")
    set_session(request, "s_nif")
    set_session(request, "s_cip")
    set_session(request, "s_lopd")
    return redirect("patients2")


@group_required("admins", "managers", "employee")
@never_cache
def patients2_export_csv(request):
    columns = (
        ("Nº Historial", "n_historial"),
        ("Nombre", "nombre"),
        ("Apellido", "apellido"),
        ("Fecha de nacimiento", "fecha_nacimiento"),
        ("NIF", "nif"),
        ("CIP", "cip"),
        ("Sexo", "sexo"),
        ("Teléfono", "telefono1"),
        ("Código postal", "cod_postal"),
        ("Correo electrónico", "email"),
        ("Domicilio", "domicilio"),
        ("Localidad", "locality"),
        ("Provincia", "province"),
        ("Nacionalidad", "origin__nationality"),
        ("País de nacimiento", "origin__country__nombre"),
        ("Etnia", "origin__etnia__name"),
        ("Observaciones", "observaciones"),
    )
    headers, fields = zip(*columns)
    response = HttpResponse(
        "\ufeff",
        content_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="pacientes.csv"'},
    )
    writer = csv.writer(response)
    writer.writerow(headers)
    rows = _patients2_queryset(request).exclude(activo=False).values_list("pk", *fields)
    for _, *row in rows.iterator():
        # Keep patient-entered text from being interpreted as a spreadsheet formula.
        writer.writerow(
            "'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value
            for value in row
        )
    return response


'''
    Patients
'''
def get_owner_id(user):
    groups = user.groups.all().values_list('name', flat=True)
    if "managers" in groups or "admins" in groups:
        return user.id
    elif "employee" in groups:
        return user.employee_profile.company.manager.id
    return None

def get_shared_patient(search_list, user_id):
    query = Q()
    if len(search_list) > 0:
        query = Q(**{"patient__nombre__icontains": search_list[0]})
        if len(search_list) > 1:
            query &= Q(**{"patient__apellido__icontains": search_list[1]})
        else:
            query |= Q(**{"patient__apellido__icontains": search_list[0]})
    #return list(PatientShared.objects.filter(name_query).filter(user__id=user_id).values_list('patient', flat=True))
    return [item.patient for item in PatientShared.objects.filter(query).filter(user__id=user_id)]

def sort_patients(items, sort_by="", sort_direction="asc"):
    """Sort the patient list only by fields exposed as sortable in the UI."""
    sortable_fields = {"name", "cip", "age", "lopd"}
    if sort_by not in sortable_fields:
        return items

    reverse = sort_direction == "desc"
    if sort_by == "name":
        key = lambda patient: patient.full_name.casefold()
    elif sort_by == "cip":
        key = lambda patient: (patient.cip or "").casefold()
    elif sort_by == "age":
        key = lambda patient: patient.age
    else:
        key = lambda patient: patient.lopd_signed

    # Keep patients without a value at the end in either direction.
    patients_with_value = [patient for patient in items if key(patient) != ""]
    patients_without_value = [patient for patient in items if key(patient) == ""]
    return sorted(patients_with_value, key=key, reverse=reverse) + patients_without_value


def get_patients(user, search_value="", start=0, end=50, lopd_signed=True, sort_by="", sort_direction="asc"):
    #filters_to_search = ["n_historial__icontains", "nombre__icontains", "apellido__icontains", "cip__icontains"]
    filters_to_search = ["n_historial__icontains", "cip__icontains"]

    search_list = search_value.split(" ", 1)
    full_query = Q()
    if search_value != "":
        for myfilter in filters_to_search:
            full_query |= Q(**{myfilter: search_value})

        name_query = Q(**{"nombre__icontains": search_list[0]})
        if len(search_list) > 1:
            name_query &= Q(**{"apellido__icontains": search_list[1]})
        else:
            name_query |= Q(**{"apellido__icontains": search_list[0]})
        full_query |= name_query

    #user_id = user.id
    user_id = get_owner_id(user)
    #full_query &= Q(**{'id_user': user_id})
    comp = Company.get_by_user(user)
    full_query &= (Q(**{'id_user__company': comp}) | Q(**{'id_user__user_companies__in': [comp]}))

    # Pacientes con lopd firmada
    lopd_patient_ids = LOPDConsents.objects.all().distinct().values_list('paciente', flat=True)

    if lopd_signed:
        # Pacientes compartidos
        #shared_list = [item.patient for item in PatientShared.objects.filter(user__id=user_id)]
        shared_list = get_shared_patient(search_list, user_id)
        
        #lopd_list = list(Pacientes.objects.filter(full_query).filter(id__in=lopd_patient_ids)[start:end])
        lopd_list = list(Pacientes.objects.filter(full_query).filter(id__in=lopd_patient_ids))

        # Pacientes sin lopd firmada pero creados en los últimos 15 días
        try:
            lopd_limit = int(get_config_value("LOPD_{}".format(user_id), LOPD_LIMIT))
        except:
            lopd_limit = LOPD_LIMIT
        limit = datetime.today() - timedelta(days=lopd_limit)
        date_list = list(Pacientes.objects.filter(full_query).exclude(id__in=lopd_patient_ids).filter(created_at__gte=limit))

        return sort_patients(date_list + lopd_list + shared_list, sort_by, sort_direction)[start:end]
    else:
        items = list(Pacientes.objects.filter(full_query).exclude(id__in=lopd_patient_ids))
        return sort_patients(items, sort_by, sort_direction)[start:end]

def get_patient_context(user, search_value="", start=0, end=50, lopd_signed=True, sort_by="", sort_direction="asc"):
    context = {'sort_by': sort_by, 'sort_direction': sort_direction}
    if (search_value == ""):
        context.update({
            'items': get_patients(user, search_value, start, end, lopd_signed, sort_by, sort_direction),
            'start': (start+end), 'end': (end+end), 'lopd_signed': lopd_signed,
        })
    else:
        context['items'] = get_patients(user, search_value, start, end, lopd_signed, sort_by, sort_direction)
    return context

@group_required("admins","managers", "employee")
def patients(request):
    return render(request, "patients/patients.html", {})
    #return render(request, "patients/patients.html", get_patient_context(request.user))

@group_required("admins","managers", "employee")
def patient_list(request):
    start = int(request.GET["start"]) if "start" in request.GET else 0
    end = int(request.GET["end"]) if "end" in request.GET else 10
    sort_by = get_param(request.GET, "sort")
    sort_direction = get_param(request.GET, "direction")
    return render(request, "patients/patient-list.html", get_patient_context(request.user, "", start, end, True, sort_by, sort_direction))

@group_required("admins", "managers")
def patient_list_nolopd(request):
    start = int(request.GET["start"]) if "start" in request.GET else 0
    end = int(request.GET["end"]) if "end" in request.GET else 10
    return render(request, "patients/patient-list.html", get_patient_context(request.user, "", start, end, False))

@group_required("admins", "managers", "employee")
def patient_search(request):
    import base64
    search_value = get_param(request.GET, "s-name")
    sort_by = get_param(request.GET, "sort")
    sort_direction = get_param(request.GET, "direction")
    list_users = get_patient_context(request.user, search_value, sort_by=sort_by, sort_direction=sort_direction)
    if list_users["items"] != []:
        return render(request, "patients/patient-list.html", list_users)
    else:
        list_users = get_patient_context(request.user, search_value, lopd_signed=False, sort_by=sort_by, sort_direction=sort_direction)
        #print(list_users)
        if (len(list_users["items"]) == 1):
            url_abs = request.build_absolute_uri(reverse('patient-lopd-generate-document2', kwargs={'patient_id': list_users["items"][0].id}))
            qrcode = generate_qr("{}".format(url_abs), "")
            qrcode_base64 = base64.b64encode(qrcode).decode()
            return render(request, "patients/patient-nolopd.html", {'qrcode': qrcode_base64})
        else:
            list_users["items"] = []
            return render(request, "patients/patient-list.html",list_users)

@group_required("admins","managers","employee")
def patient_new(request):
    obj = Pacientes.objects.create(id_user=request.user)
    po, created = PatientOrigin.objects.get_or_create(patient=obj)
    return redirect(reverse('patient-view', kwargs={'patient_id': obj.id}))

@group_required("admins","managers")
def patient_remove_msg(request):
    context = {'user': request.user, 'patient': get_or_none(Pacientes, request.GET["obj_id"])}
    return render(request, "patients/patient-remove-dialog.html", context)

@group_required("admins","managers","employee")
def patient_soft_remove(request):
    obj = get_or_none(Pacientes, request.GET["obj_id"]) if "obj_id" in request.GET else None
    if obj != None:
        obj.activo = False
        obj.save()
        #obj.delete()
    return render(request, "patients/patient-list.html", get_patient_context(request.user))

@group_required("admins","managers")
def patient_remove(request):
    obj = get_or_none(Pacientes, request.GET["obj_id"]) if "obj_id" in request.GET else None
    if obj != None:
        obj.delete()
    return render(request, "patients/patient-list.html", get_patient_context(request.user))

@group_required("admins", "managers")
def patient_evolutionaries(request):
    ev_list = Evolutionary.objects.filter(matter__contains="Derivación", patient__id_user = request.user.id)
    return render(request, "patients/evolutionary/evo-list.html", {'ev_list': ev_list})

def get_obs_answer(question, text):
    if "{}: Si".format(question) in text:
        return "Si"
    if "{}: No".format(question) in text:
        return "No"
    return "-"

@group_required("admins")
def patient_evolutionaries_csv(request):
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="derivaciones.csv"'

    writer = csv.writer(response, delimiter='|')
    ev_list = Evolutionary.objects.filter(matter__contains="Derivación")

    header = [
        'Paciente', 
        'Genero', 
        'Teléfono', 
        'Asunto', 
        'Fecha', 
        'Profesional',
        'Organización',
        '¿La persona vive sola?',
        '¿Vive con alguna persona cuidadora de similar edad y/o personas con discapacidad,con problemas de salud mental, menores de edad?',
        '¿Cuenta con una red social en la que poder apoyarse?',
        '¿Existe barrera idiomática?',
        '¿Migrante?',
        '¿Está en situación de dependencia?',
        '¿Población excluida de Tarjeta Sanitaria?',
        '¿Recibe algún tipo de ayuda?',
        '¿Discapacidad reconocida?',
        '¿Cuenta con una vivienda que reúna las condiciones de habitabilidad?',
        'Observaciones'
    ]

    #writer.writerow(['Paciente', 'Genero', 'Teléfono', 'Asunto', 'Fecha', 'Observaciones'])
    writer.writerow(header)
    for ev in ev_list:
        name = "{} {}".format(ev.patient.nombre, ev.patient.apellido)
        prof = ev.observations[(ev.observations.find("Profesional:")+12):ev.observations.find("Observaciones:")-5]
        obs = ev.observations[(ev.observations.find("Observaciones:")+14):] if "Observaciones:" in ev.observations else ev.observations
        q1 = get_obs_answer("¿La persona vive sola?", ev.observations)
        q2 = get_obs_answer("¿Vive con alguna persona cuidadora de similar edad y/o personas con discapacidad,con problemas de salud mental, menores de edad?", ev.observations)
        q3 = get_obs_answer("¿Cuenta con una red social en la que poder apoyarse?", ev.observations)
        q4 = get_obs_answer("¿Existe barrera idiomática?", ev.observations)
        q5 = get_obs_answer("¿Migrante?", ev.observations)
        q6 = get_obs_answer("¿Está en situación de dependencia?", ev.observations)
        q7 = get_obs_answer("¿Población excluida de Tarjeta Sanitaria?", ev.observations)
        q8 = get_obs_answer("¿Recibe algún tipo de ayuda?", ev.observations)
        q9 = get_obs_answer("¿Discapacidad reconocida?", ev.observations)
        q10 = get_obs_answer("¿Cuenta con una vivienda que reúna las condiciones de habitabilidad?", ev.observations)
        org = ev.matter[(ev.matter.find("Derivación a: ")+14):]
        writer.writerow([name, ev.patient.sexo, ev.patient.telefono1, ev.matter, ev.date, prof, org, q1, q2, q3, q4, q5, q6, q7, q8, q9, q10, obs])
    return response

@group_required("admins", "managers")
def patient_import(request):
    #['ESTADO', 'Marca temporal', 'Puntuación', 'NOMBRE COMPLETO', 'SEXO:', 'NÚMERO DE PASAPORTE (de NIE en su caso) (no importa que esté caducado)', 'TEL. DE CONTACTO', 'E-MAIL', 'FECHA DE NACIMIENTO', 'DOMICILIO', 'NACIONALIDAD Y PAIS DONDE NACISTE:', 'QUE IDIOMAS HABLAS:', 'LOCALIDAD:', 'PROVINCIA:', 'Acepta politica de privacidad', 'Acepta politica de PROTECCIÓN DE DATOS', 'CÓDIGO POSTAL', 'documento identificacion NIE O PASAPORTE', 'Alta CP', 'IV subido a CP', 'Columna 18', 'Columna 14']
    try:
        file_list = request.FILES.getlist('file')
        for f in file_list:
            #dataReader = csv.reader(f.read().decode("utf-8").splitlines(), delimiter=",", quotechar='"')
            dataReader = csv.reader(f.read().decode("utf-8").splitlines(), delimiter=",")
            i = 0
            for row in dataReader:
                if i > 0:
                    #print(row)
                    nif = row[5]
                    #print(nif)
                    p = Pacientes.objects.filter(nif=nif).first()
                    if p == None:
                        p = Pacientes.objects.create(id_user=request.user, nif=nif)
                        PatientOrigin.objects.create(patient=p)
                    p.nombre = row[3]
                    p.sexo = "H" if row[4] == "Hombre" else "M"
                    p.telefono1 = get_int(row[6])
                    p.email = row[7]
                    try:
                        p.fecha_nacimiento = datetime.strptime(row[8], "%d/%m/%Y")
                    except:
                        pass
                    p.domicilio = row[9]
                    p.locality = row[12]
                    p.province = row[13]
                    p.cod_postal = get_int(row[16])
                    p.save()

                    p.origin.nationality = row[10]
                    #row[11] Idiomas
                    p.origin.save()
                i += 1
    except Exception as e:
        print(e)
    return render(request, "patients/patient-list.html", get_patient_context(request.user))
 
@group_required("admins", "managers")
def patient_import_documents(request):
    try:
        file_list = request.FILES.getlist('file')
        comp = Company.get_by_user(request.user)
        patient_list = []
        for f in file_list:
            nif = f.name.split("_")[2] if "signed_consent" in f.name else f.name.split("_")[1]
            p = Pacientes.objects.filter(nif=nif, id_user=request.user).first()
            patient_list.append(p)
            lopd = LOPDConsents.objects.create(paciente=p, document=f, company=comp)
            try:
                #send_import_doc_email(request.META['HTTP_HOST'], [p.email], p.full_name, f.name)
                subject = get_account_config_value("email_vulnera_file_subject")
                body = get_account_config_value("email_vulnera_file_body")
                body = body.replace("__NAME__", p.full_name).replace("__URL__", f'https://{request.META["HTTP_HOST"]}/pwa/')
                send_common_email([p.email], subject, body)
            except Exception as e:
                print(e)
        #send_import_doc_email(request.META['HTTP_HOST'], ["zebenperez@gmail.com"], "Zeben Pérez", file_name)
    except Exception as e:
        print(e)
    return render(request, "patients/patient-import-dialog.html", {"patient_list": patient_list})
 
'''
    Patient
'''
@group_required("admins","managers","employee")
def patient_view(request, patient_id):
    patient = get_or_none(Pacientes, patient_id)
    po, created = PatientOrigin.objects.get_or_create(patient=patient)
    purchases = Invoice.objects.filter(
        company=request.user.company,
        typeinv="TPV",
        client__code="PACIENTE-{}".format(patient.id),
    )
    context = {
        'obj': patient,
        'country_list': Paises.objects.all(),
        'etnia_list': Etnia.objects.all(),
        'tpv_purchases_count': purchases.count(),
    }
    return render(request, "patient/patient-view.html", context)


@group_required("admins", "managers", "employee")
def patient_purchases(request):
    patient = get_or_none(Pacientes, get_param(request.GET, "obj_id"))
    if patient is None:
        return HttpResponseBadRequest("Paciente no encontrado.")

    purchases = Invoice.objects.filter(
        company=request.user.company,
        typeinv="TPV",
        client__code="PACIENTE-{}".format(patient.id),
    ).select_related("client").prefetch_related("lines__product").order_by("-date")
    return render(request, "patient/purchases/purchases-list.html", {"obj": patient, "purchases": purchases})

@group_required("admins","managers","employee")
def patient_form(request):
    patient = get_or_none(Pacientes, get_param(request.GET, "obj_id"))
    context = {'obj': patient, 'country_list': Paises.objects.all(), 'etnia_list': Etnia.objects.all()}
    return render(request, "patient/patient-personal.html", context)

@group_required("admins","managers")
def patient_qr_generate(request):
    obj = get_or_none(Pacientes, get_param(request.GET, "obj_id"))

    url = "{}{}".format(PATIENT_URL, obj.id)
    path = os.path.join(BASE_DIR, "static", "imgs", "logo-capsulae.jpg")
    img_data = ContentFile(generate_qr(url, path))
    obj.qr.save('qr_{}.png'.format(obj.id), img_data, save=True)

    context = {'obj': obj, 'country_list': Paises.objects.all(), 'etnia_list': Etnia.objects.all()}
    return render(request, "patient/patient-personal.html", context)

@group_required("admins","managers")
def patient_treatment(request):
    patient = get_or_none(Pacientes, get_param(request.GET, "obj_id"))
    return render(request, "patient/treatments/treatment-list.html", {'obj': patient})

@group_required("admins","managers")
def patient_allergy(request):
    patient = get_or_none(Pacientes, get_param(request.GET, "obj_id"))
    return render(request, "patient/allergies/allergy-list.html", {'obj': patient})

@group_required("admins","managers")
def patient_lopd(request):
    patient = get_or_none(Pacientes, get_param(request.GET, "obj_id"))
    return render(request, "patient/lopd/lopd-list.html", {'obj': patient})

@group_required("admins","managers")
def patient_spd(request):
    patient = get_or_none(Pacientes, get_param(request.GET, "obj_id"))
    return render(request, "patient/spd/spd-list.html", {'obj': patient, 'advice_days': PILLBOX_ADVISE})

@group_required("admins","managers","employee")
def patient_evolutionary(request):
    patient = get_or_none(Pacientes, get_param(request.GET, "obj_id"))
    return render(request, "patient/evolutionary/evo-list.html", {'obj': patient})

@group_required("admins","managers","employee")
def patient_procedure(request):
    patient = get_or_none(Pacientes, get_param(request.GET, "obj_id"))
    return render(request, "patient/procedures/procedure-list.html", {'obj': patient})

@group_required("admins","managers")
def patient_params(request):
    patient = get_or_none(Pacientes, get_param(request.GET, "obj_id"))
    return render(request, "patient/parameters/param-list.html", {'obj': patient})

@group_required("admins","managers")
def patient_telegram(request):
    patient = get_or_none(Pacientes, get_param(request.GET, "obj_id"))
    return render(request, "patient/telegram/chat-list.html", {'obj': patient})

@group_required("admins","managers")
def patient_diagnoses(request):
    patient = get_or_none(Pacientes, get_param(request.GET, "obj_id"))
    return render(request, "patient/diagnoses/diagnosis-list.html", {'obj': patient})

@group_required("admins","managers")
def patient_dispensations(request):
    patient = get_or_none(Pacientes, get_param(request.GET, "obj_id"))
    return render(request, "patient/dispensations/dispensations-list.html", {'obj': patient})

@group_required("admins","managers")
def patient_bibliomecum(request):
    patient = get_or_none(Pacientes, get_param(request.GET, "obj_id"))
    return render(request, "bibliomecum/receipts-list.html", {'obj': patient})


'''
    Patient Org
'''
@group_required("admins","managers")
def patient_orgs(request):
    patient = get_or_none(Pacientes, get_param(request.GET, "obj_id"))
    return render(request, "patient/patient-orgs.html", {'obj': patient})

@group_required("admins","managers")
def patient_org_form(request):
    try:
        patient = get_or_none(Pacientes, request.GET["patient_id"])
        
        if "obj_id" in request.GET:
            obj = get_or_none(PatientOrg, request.GET['obj_id'])  
        else:
            obj = PatientOrg.objects.create(patient=patient)
        org_list = Organization.objects.all()
        return render(request, "patient/patient-org-form.html", {'obj': obj, 'org_list': org_list})
    except Exception as e:
        print(e)
        return render(request, 'error_exception.html', {'exc':show_exc(e)})

@group_required("admins","managers")
def patient_org_remove(request):
    try:
        po = get_or_none(PatientOrg, request.GET["obj_id"])
        patient = po.patient
        po.delete()
        return render(request, "patient/patient-orgs.html", {'obj': patient, 'advice_days': PILLBOX_ADVISE})
    except Exception as e:
        return render(request, 'error_exception.html', {'exc':show_exc(e)})

'''
    Patient Shared
'''
@group_required("admins","managers")
def patient_shared_form(request):
    try:
        obj = get_or_none(Pacientes, request.GET["patient_id"])
        comp_list = Company.objects.all()
        return render(request, "patient/patient-shared-form.html", {'obj': obj, 'comp_list': comp_list})
    except Exception as e:
        print(e)
        return render(request, 'error_exception.html', {'exc':show_exc(e)})

@group_required("admins","managers")
def patient_shared_save(request):
    try:
        patient = get_or_none(Pacientes, get_param(request.POST, "patient"))
        comp = get_or_none(Company, get_param(request.POST, "comp"))
        PatientShared.objects.create(patient=patient, user=comp.manager)
        return render(request, "patient/patient-orgs.html", {'obj': patient})
        #return render(request, "patient/patient-shared-form.html", {'obj': obj, 'comp_list': comp_list})
    except Exception as e:
        print(e)
        return render(request, 'error_exception.html', {'exc':show_exc(e)})

@group_required("admins","managers")
def patient_shared_remove(request):
    try:
        obj = get_or_none(PatientShared, get_param(request.GET, "obj_id"))
        if obj != None:
            patient = obj.patient
            obj.delete()
        return render(request, "patient/patient-orgs.html", {'obj': patient})
    except Exception as e:
        print(e)
        return render(request, 'error_exception.html', {'exc':show_exc(e)})

#@group_required("admins","managers")
def patient_shared_lopd(request, obj_id):
    context={}
    try:
        ps =get_or_none(PatientShared, obj_id)
        context['patient'] = ps.patient
        context['company'] = ps.user.company
    except Exception as e:
        print(e)
    return render(request, "patient/lopd/lopd-document-template2.html", context)


'''
    Treatment
'''
#def add_medication_to_treatment(treatment, medic):
#    medic_json = medic.toJSON()
#    mt, created = MedicamentoTratamiento.objects.get_or_create(tratamiento=treatment)
#    mt.name = medic_json["name"]
#    mt.cn = medic_json["cn"]
#    mt.code = medic_json["code"]
#    mt.principles = medic_json["principles"]
#    mt.atcs = ','.join([item["codigo"] for item in medic_json["atcs"]])
#    mt.save()
#
#@group_required("admins","managers")
#def patient_treatment_form(request):
#    try:
#        patient = get_or_none(Pacientes, get_param(request.GET, "patient_id"))
#        if patient == None:
#            return render(request, 'error_exception.html', {'exc':'Paciente no encontrado!'})
#
#        obj = get_or_none(Tratamiento, request.GET["obj_id"]) if "obj_id" in request.GET else Tratamiento.objects.create(paciente=patient)
#
#        medic = get_or_none(AempsCache, get_param(request.GET, "medication_id"))
#        if medic != None:
#            add_medication_to_treatment(obj, medic)
#
#        return render(request, "patient/treatments/treatment-form.html", {'obj': obj, 'med': obj.medicamentos.first()})
#    except Exception as e:
#        return render(request, 'error_exception.html', {'exc':show_exc(e)})
#
#@group_required("admins","managers")
#def patient_treatment_soft_remove(request):
#    try:
#        obj = get_or_none(Tratamiento, request.GET["obj_id"])
#        obj.activo = False
#        obj.save()
#
#        return render(request, "patient/treatments/treatment-list.html", {'obj': obj.patient})
#    except Exception as e:
#        return render(request, 'error_exception.html', {'exc':show_exc(e)})
#
#@group_required("admins","managers")
#def patient_treatment_remove(request):
#    try:
#        obj = get_or_none(Tratamiento, request.GET["obj_id"])
#        patient = obj.paciente
#        obj.delete()
#
#        return render(request, "patient/treatments/treatment-list.html", {'obj': patient})
#    except Exception as e:
#        return render(request, 'error_exception.html', {'exc':show_exc(e)})
#
#@group_required("admins","managers")
#def patient_treatment_medication_search(request):
#    patient_id = get_param(request.GET, "patient_id")
#    search_value = get_param(request.GET, "value")
#    return render(request, "patient/treatments/medication-list.html", {'patient_id': patient_id, 'items': get_medication(search_value)})
#
#@group_required("admins","managers")
#def patient_complement_form(request):
#    try:
#        patient = get_or_none(Pacientes, get_param(request.GET, "patient_id"))
#        if patient == None:
#            return render(request, 'error_exception.html', {'exc':'Paciente no encontrado!'})
#
#        obj = get_or_none(Tratamiento, request.GET["obj_id"]) if "obj_id" in request.GET else Tratamiento.objects.create(paciente=patient)
#        ct = ComplementoTratamiento.objects.create(tratamiento=obj) if obj.complementos.all().first() == None else obj.complementos.all().first()
#
#        return render(request, "patient/treatments/complement-form.html", {'obj': obj, 'complement': ct})
#    except Exception as e:
#        return render(request, 'error_exception.html', {'exc':show_exc(e)})
#
#@group_required("admins","managers")
#def patient_treatments_print(request, patient_id):
#    try:
#        patient = get_or_none(Pacientes, patient_id)
#        context = get_values_to_summary_print(patient, request.get_host())
#
#        html_template = render_to_string('patient/treatments/treatments-print.html', context)
#        pdf_file = HTML(string=html_template).write_pdf()
#        response = HttpResponse(pdf_file, content_type='application/pdf')
#        response['Content-Disposition'] = 'filename="tratamientos.pdf"'
#        response['Content-Transfer-Encoding'] = 'binary'
#        return response
#
#        #return render(request, "patient/treatments/treatments-print.html", context)
#    except Exception as e:
#        print(e)
#        return render(request, 'error_exception.html', {'exc':show_exc(e)})
#
#@group_required("admins","managers")
#def patient_treatments_print_tags(request, patient_id):
#    try:
#        patient = get_or_none(Pacientes, patient_id)
#        tratamientos = Tratamiento.objects.filter(paciente=patient, activo=True)
#
#        context = {'url_base' : request.get_host(), 'tratamientos': tratamientos, 'paciente': patient}
#        return render(request, "patient/treatments/treatments-print-tags.html", context)
#    except Exception as e:
#        print(e)
#        return render(request, 'error_exception.html', {'exc':show_exc(e)})
#
#@group_required("admins","managers")
#def patient_summary(request, patient_id):
#    try:
#        patient = get_or_none(Pacientes, patient_id)
#        context = get_values_to_summary_print(patient, request.get_host())
#        return render(request, "patient/treatments/summary-print.html", context)
#    except Exception as e:
#        print(e)
#        return render(request, 'error_exception.html', {'exc':show_exc(e)})
#
#@group_required("admins","managers")
#def patient_interactions_comment(request):
#    patient = get_or_none(Pacientes, get_param(request.GET, "patient_id"))
#    if patient == None:
#        return render(request, 'error_exception.html', {'exc':'Paciente no encontrado!'})
#    return render(request, "patient/treatments/interactions-comment.html", {'obj': patient,})
#
#@group_required("admins","managers")
#def patient_interactions_print(request):
#    try:
#        patient = get_or_none(Pacientes, request.POST["patient_id"])
#        comments = request.POST["comments"]
#        context = get_values_to_interactions_print(patient, comments, request.get_host())
#        return render(request, "patient/treatments/interactions-print.html", context)
#    except Exception as e:
#        print(e)
#        return render(request, 'error_exception.html', {'exc':show_exc(e)})
#
'''
    Procedure
'''
@group_required("admins","managers","employee")
def patient_procedure_form(request):
    try:
        patient = get_or_none(Pacientes, get_param(request.GET, "patient_id"))
        if patient == None:
            return render(request, 'error_exception.html', {'exc':'Paciente no encontrado!'})

        obj = get_or_none(PatientProcedure, request.GET["obj_id"]) if "obj_id" in request.GET else PatientProcedure.objects.create(patient=patient)
        return render(request, "patient/procedures/procedure-form.html", {'obj': obj, 'procedure_list': Procedure.objects.all()})
    except Exception as e:
        return render(request, 'error_exception.html', {'exc':show_exc(e)})


@group_required("admins","managers","employee")
def patient_procedure_remove(request):
    try:
        obj = get_or_none(PatientProcedure, request.GET["obj_id"])
        patient = obj.patient
        obj.delete()

        return render(request, "patient/procedures/procedure-list.html", {'obj': patient})
    except Exception as e:
        return render(request, 'error_exception.html', {'exc':show_exc(e)})

@group_required("admins","managers","employee")
def patient_procedure_file_add(request):
    try:
        obj = get_or_none(PatientProcedure, request.POST["obj_id"])
        if obj != None:
            file_list = request.FILES.getlist('file')
            for f in file_list:
                obj_doc = PatientProcedureDoc.objects.create(procedure=obj)
                obj_doc.doc = f
                obj_doc.save()

        return render(request, "patient/procedures/file-list.html", {"obj": obj,})
    except Exception as e:
        return render(request, 'error_exception.html', {'exc':show_exc(e)})

@group_required("admins","managers","employee")
def patient_procedure_file_remove(request):
    try:
        obj = get_or_none(PatientProcedureDoc, request.GET["obj_id"])
        if obj != None:
            procedure = obj.procedure
            obj.doc.delete(save=False)
            obj.delete()

        return render(request, "patient/procedures/file-list.html", {"obj": procedure,})
    except Exception as e:
        return render(request, 'error_exception.html', {'exc':show_exc(e)})



'''
    Allergy
'''
@group_required("admins","managers")
def patient_allergy_excipients(request):
    try:
        patient = get_or_none(Pacientes, get_param(request.GET, "patient_id"))
        if patient == None:
            return render(request, 'error_exception.html', {'exc':'Paciente no encontrado!'})

        if "obj_id" in request.GET:
            edo = get_or_none(Excipientesedo, request.GET["obj_id"])
            AlergiasExcipientes.objects.create(n_orden=patient, edo=edo)

        edo_list = [item.edo.codigoedo for item in patient.alergias_excipientes.all()]
        item_list = Excipientesedo.objects.all().exclude(codigoedo__in=edo_list)
        return render(request, "patient/allergies/excipient-list.html", {'obj': patient, 'item_list': item_list})
    except Exception as e:
        return render(request, 'error_exception.html', {'exc':show_exc(e)})

@group_required("admins","managers")
def patient_allergy_principles(request):
    try:
        patient = get_or_none(Pacientes, get_param(request.GET, "patient_id"))
        if patient == None:
            return render(request, 'error_exception.html', {'exc':'Paciente no encontrado!'})

        if "obj_id" in request.GET:
            pa = get_or_none(PrincipiosActivos, request.GET["obj_id"], "codigoprincipioactivo")
            AlergiasPrincipios.objects.create(paciente=patient, principio_activo=pa)

        p_list = []
        for item in patient.alergias_principios.all():
            if item.principio_activo != None:
                p_list.append(item.principio_activo.codigoprincipioactivo)
        item_list = PrincipiosActivos.objects.all().exclude(codigoprincipioactivo__in=p_list)
        return render(request, "patient/allergies/principles-list.html", {'obj': patient, 'item_list': item_list})
    except Exception as e:
        return render(request, 'error_exception.html', {'exc':show_exc(e)})


@group_required("admins","managers")
def patient_allergy_excipient_remove(request):
    try:
        obj = get_or_none(AlergiasExcipientes, request.GET["obj_id"])
        patient = obj.n_orden
        obj.delete()

        ae_list = AlergiasExcipientes.objects.filter(n_orden = patient.id)
        return render(request, "patient/allergies/allergy-list.html", {'obj': patient})
    except Exception as e:
        return render(request, 'error_exception.html', {'exc':show_exc(e)})

@group_required("admins","managers")
def patient_allergy_principle_remove(request):
    try:
        obj = get_or_none(AlergiasPrincipios, request.GET["obj_id"])
        patient = obj.paciente
        obj.delete()

        return render(request, "patient/allergies/allergy-list.html", {'obj': patient})
    except Exception as e:
        return render(request, 'error_exception.html', {'exc':show_exc(e)})

@group_required("admins","managers")
def patient_allergy_excipients_search(request):
    try:
        patient = get_or_none(Pacientes, get_param(request.GET, "patient_id"))
        if patient == None:
            return render(request, 'error_exception.html', {'exc':'Paciente no encontrado!'})

        value = get_param(request.GET, "s-name")
        if value != "":
            item_list = patient.alergias_excipientes.filter(edo__edo__icontains=value)
        else:
            item_list = patient.alergias_excipientes.all()

        return render(request, "patient/allergies/allergy-list-excipient-list.html", {'exp_list': item_list,})
    except Exception as e:
        return render(request, 'error_exception.html', {'exc':show_exc(e)})

@group_required("admins","managers")
def patient_allergy_principles_search(request):
    try:
        patient = get_or_none(Pacientes, get_param(request.GET, "patient_id"))
        if patient == None:
            return render(request, 'error_exception.html', {'exc':'Paciente no encontrado!'})

        value = get_param(request.GET, "s-name-pri")
        if value != "":
            item_list = patient.alergias_principios.filter(principio_activo__principioactivo__icontains=value)
        else:
            item_list = patient.alergias_principios.all()

        print(item_list)
        return render(request, "patient/allergies/allergy-list-principles-list.html", {'pri_list': item_list,})
    except Exception as e:
        return render(request, 'error_exception.html', {'exc':show_exc(e)})

@group_required("admins","managers")
def patient_allergy_excipient_list_search(request):
    try:
        patient = get_or_none(Pacientes, get_param(request.GET, "patient_id"))
        if patient == None:
            return render(request, 'error_exception.html', {'exc':'Paciente no encontrado!'})

        if "obj_id" in request.GET:
            edo = get_or_none(Excipientesedo, request.GET["obj_id"])
            AlergiasExcipientes.objects.create(n_orden=patient, edo=edo)

        value = get_param(request.GET, "s-exc-name")

        edo_list = [item.edo.codigoedo for item in patient.alergias_excipientes.all()]
        item_list = Excipientesedo.objects.filter(edo__icontains=value).exclude(codigoedo__in=edo_list)
        return render(request, "patient/allergies/excipient-list-rows.html", {'obj': patient, 'item_list': item_list})
    except Exception as e:
        return render(request, 'error_exception.html', {'exc':show_exc(e)})

@group_required("admins","managers")
def patient_allergy_principles_list_search(request):
    try:
        patient = get_or_none(Pacientes, get_param(request.GET, "patient_id"))
        if patient == None:
            return render(request, 'error_exception.html', {'exc':'Paciente no encontrado!'})

        if "obj_id" in request.GET:
            pa = get_or_none(PrincipiosActivos, request.GET["obj_id"], "codigoprincipioactivo")
            AlergiasPrincipios.objects.create(paciente=patient, principio_activo=pa)

        value = get_param(request.GET, "s-pri-name")

        p_list = []
        for item in patient.alergias_principios.all():
            if item.principio_activo != None:
                p_list.append(item.principio_activo.codigoprincipioactivo)
        item_list = PrincipiosActivos.objects.filter(principioactivo__icontains=value).exclude(codigoprincipioactivo__in=p_list)
        return render(request, "patient/allergies/principles-list-rows.html", {'obj': patient, 'item_list': item_list})
    except Exception as e:
        return render(request, 'error_exception.html', {'exc':show_exc(e)})


'''
    Lopd
'''
@group_required("admins","managers","employee")
def patient_lopd_add(request):
    import unicodedata
    from django.core.files.storage import FileSystemStorage

    try:
        obj_id = request.POST["obj_id"]
        signed_doc = request.FILES["file"]

        upload_name = unicodedata.normalize('NFKD', signed_doc.name).encode('ascii', 'ignore').decode('ascii')
        fs = FileSystemStorage()
        filename = fs.save(upload_name, signed_doc)

        patient = get_or_none(Pacientes, obj_id)
        if patient != None:
            lopd = LOPDConsents.objects.create(paciente = patient, document = filename)
            #lopd = LOPDConsents.objects.create(paciente = patient, document = signed_doc)
        return render(request, "patient/lopd/lopd-list.html", {'obj': patient})
    except Exception as e:
        print(e)
        return render(request, 'error_exception.html', {'msg': str(e)})

@group_required("admins","managers","employee")
def patient_lopd_remove(request):
    try:
        obj_id = request.GET["obj_id"]
        obj = get_or_none(LOPDConsents, obj_id)
        patient = obj.paciente
        obj.document.delete(save=True)
        obj.delete()

        return render(request, "patient/lopd/lopd-list.html", {'obj': patient})
    except Exception as e:
        print(e)
        return render(request, 'error_exception.html', {'msg': str(e)})

def get_lopd_template(template, patient):
    if template == None:
        return ""

    MESES = {
        1: "enero", 2: "febrero", 3: "marzo", 4: "abril", 5: "mayo", 6: "junio", 7: "julio", 8: "agosto",
        9: "septiembre", 10: "octubre", 11: "noviembre", 12: "diciembre"
    }
    now = datetime.now()
    date = f"{now.day:02d} de {MESES[now.month]} de {now.year}"

    temp = template.temp.replace("__PATIENT_HIST__", patient.n_historial)
    temp = temp.replace("__PATIENT_QR__", patient.qr.url if patient.qr else "")
    temp = temp.replace("__PATIENT_NAME__", patient.nombre)
    temp = temp.replace("__PATIENT_SURNAME__", patient.apellido)
    temp = temp.replace("__PATIENT_NIF__", patient.nif)
    temp = temp.replace("__PATIENT_CIP__", patient.cip)
    temp = temp.replace("__DATE__", date)
    return temp


@group_required("admins","managers","employee")
def patient_lopd_generate_document(request, patient_id):
    context={}

    try:
        patient = Pacientes.objects.get(pk=patient_id)
        #comp = Company.get_by_user(request.user)
        comp = Company.get_by_user(patient.owner)
        template = comp.lopd_temps.filter(name="consent").first()
        #print(template)
        temp = get_lopd_template(template, patient)

        context['patient'] = patient
        context['company'] = comp 
        context['temp'] = temp
        #context['company'] = request.user.company
    except Exception as e:
        print(e)
    return render(request, "patient/lopd/lopd-document-template.html", context)

#@group_required("admins","managers")
def patient_lopd_generate_document2(request, patient_id):
    context={}

    try:
        patient = Pacientes.objects.get(pk=patient_id)
        comp = Company.get_by_user(patient.owner)
        template = comp.lopd_temps.filter(name="consent").first()
        temp = get_lopd_template(template, patient)

        context['patient'] = patient
        context['company'] = comp 
        context['temp'] = temp
        #context['company'] = Company.get_by_user(patient.owner)
        #context['company'] = request.user.company
    except Exception as e:
        print(e)
    return render(request, "patient/lopd/lopd-document-template2.html", context)

def patient_lopd_generate_document3(request, patient_id):
    context={}
    try:
        patient = Pacientes.objects.get(pk=patient_id)
        comp = Company.get_by_user(patient.owner)
        context = {'patient': patient, 'company': comp, 'date': datetime.now()}
    except Exception as e:
        print(e)
    return render(request, "patient/lopd/lopd-document-template3.html", context)

def patient_lopd_generate_document4(request, patient_id):
    context={}
    try:
        patient = Pacientes.objects.get(pk=patient_id)
        comp = Company.get_by_user(patient.owner)
        context = {'patient': patient, 'company': comp, 'date': datetime.now()}
    except Exception as e:
        print(e)
    return render(request, "patient/lopd/lopd-document-template4.html", context)

def patient_lopd_generate_signed_document(request, patient_id):
    context = {}
    response ="<h3>400 BAD REQUEST</h3>"
    if request.method =="POST":
        company_id = get_param(request.POST, "company", None)
        signature = get_param(request.POST, "patient_signature", None)
        check1 = get_param(request.POST, "check1", "True")
        check2 = get_param(request.POST, "check2", "True")
        check3 = get_param(request.POST, "check3", "True")
        prof_signature = get_param(request.POST, 'professional_signature', None)
        #if company_id != None and signature != None:
        if company_id != None:
            patient = Pacientes.objects.get(pk = patient_id)
            company = Company.objects.get(pk = company_id)

            check1 = "checked.png" if check1 == "True" else "unchecked.png"
            check2 = "checked.png" if check2 == "True" else "unchecked.png"
            check3 = "checked.png" if check3 == "True" else "unchecked.png"

            context = {
                'request' : request,
                'patient' : patient,
                'company' : company,
                'signature': signature,
                'check1_img': check1,
                'check2_img': check2,
                'check3_img': check3,
                'signing': True,
                'host': "%s://%s"%(request.scheme, request.META['HTTP_HOST']),

            }
            html_template = render_to_string("patient/lopd/lopd-signed-template.html", context)

            lopd_dir = os.path.abspath(os.path.join(MEDIA_ROOT, 'lopd_files'))
            if not os.path.exists(lopd_dir):
                os.makedirs(lopd_dir)

            date_str = datetime.now().strftime("%d%m%Y%H%M")
            filename = "signed_consent_{0}_{1}.pdf".format(patient.nif, date_str)
            filepath = os.path.join(lopd_dir,filename)

            consent = LOPDConsents(paciente=patient, company=company)
            with open(filepath, 'wb+') as pdf_file :
                filepath = os.path.join(lopd_dir, filename )
                pdf_content = HTML(string=html_template).write_pdf()
                pdf_file.write(pdf_content)
                consent.document.save(filename, File(pdf_file), save=True)
                consent.save()

            response = HttpResponse(pdf_content, content_type="application/pdf")
            response['Content-Disposition'] = 'filename="{0}"'.format(filename)
            response['Content-Transfer-Encoding']= 'binary'
            return response

    return HttpResponse(response)

def patient_lopd_generate_signed_document3(request, patient_id):
    context = {}
    response ="<h3>400 BAD REQUEST</h3>"
    if request.method =="POST":
        company_id = get_param(request.POST, "company", None)
        signature = get_param(request.POST, "patient_signature", None)
        prof_signature = get_param(request.POST, 'professional_signature', None)
        if company_id != None:
            patient = Pacientes.objects.get(pk = patient_id)
            company = Company.objects.get(pk = company_id)

            context = {
                'request' : request,
                'patient' : patient,
                'company' : company,
                'signature': signature,
                'signing': True,
                'host': "%s://%s"%(request.scheme, request.META['HTTP_HOST']),

            }
            html_template = render_to_string("patient/lopd/lopd-signed-template3.html", context)

            lopd_dir = os.path.abspath(os.path.join(MEDIA_ROOT, 'lopd_files'))
            if not os.path.exists(lopd_dir):
                os.makedirs(lopd_dir)

            date_str = datetime.now().strftime("%d%m%Y%H%M")
            filename = "consentimiento_{0}_{1}.pdf".format(patient.nif, date_str)
            filepath = os.path.join(lopd_dir,filename)

            consent = LOPDConsents(paciente=patient, company=company)
            with open(filepath, 'wb+') as pdf_file :
                filepath = os.path.join(lopd_dir, filename )
                pdf_content = HTML(string=html_template).write_pdf()
                pdf_file.write(pdf_content)
                consent.document.save(filename, File(pdf_file), save=True)
                consent.save()

            response = HttpResponse(pdf_content, content_type="application/pdf")
            response['Content-Disposition'] = 'filename="{0}"'.format(filename)
            response['Content-Transfer-Encoding']= 'binary'
            return response

    return HttpResponse(response)

def patient_lopd_generate_signed_document4(request, patient_id):
    context = {}
    response ="<h3>400 BAD REQUEST</h3>"
    if request.method =="POST":
        company_id = get_param(request.POST, "company", None)
        #signature = get_param(request.POST, "patient_signature", None)
        #prof_signature = get_param(request.POST, 'professional_signature', None)
        if company_id != None:
            patient = Pacientes.objects.get(pk = patient_id)
            company = Company.objects.get(pk = company_id)

            context = {
                'request' : request,
                'patient' : patient,
                'company' : company,
                #'signature': signature,
                'check1_img': "checked.png" if get_param(request.POST, "check1") != "" else "unchecked.png",
                'check2_img': "checked.png" if get_param(request.POST, "check2") != "" else "unchecked.png",
                'check3_img': "checked.png" if get_param(request.POST, "check3") != "" else "unchecked.png",
                'check4_img': "checked.png" if get_param(request.POST, "check4") != "" else "unchecked.png",
                'check5_img': "checked.png" if get_param(request.POST, "check5") != "" else "unchecked.png",
                'check6_img': "checked.png" if get_param(request.POST, "check6") != "" else "unchecked.png",
                'check7_img': "checked.png" if get_param(request.POST, "check7") != "" else "unchecked.png",
                'check8_img': "checked.png" if get_param(request.POST, "check8") != "" else "unchecked.png",
                'check9_img': "checked.png" if get_param(request.POST, "check9") != "" else "unchecked.png",
                'check10_img': "checked.png" if get_param(request.POST, "check10") != "" else "unchecked.png",
                'check11_img': "checked.png" if get_param(request.POST, "check11") != "" else "unchecked.png",
                'check12_img': "checked.png" if get_param(request.POST, "check12") != "" else "unchecked.png",
                'check13_img': "checked.png" if get_param(request.POST, "check13") != "" else "unchecked.png",
                'check14_img': "checked.png" if get_param(request.POST, "check14") != "" else "unchecked.png",
                'others': get_param(request.POST, "others"),
                'signing': True,
                'host': "%s://%s"%(request.scheme, request.META['HTTP_HOST']),

            }
            #return render(request, "patient/lopd/lopd-signed-template4.html", context)
            html_template = render_to_string("patient/lopd/lopd-signed-template4.html", context)

            lopd_dir = os.path.abspath(os.path.join(MEDIA_ROOT, 'lopd_files'))
            if not os.path.exists(lopd_dir):
                os.makedirs(lopd_dir)

            date_str = datetime.now().strftime("%d%m%Y%H%M")
            filename = "vulnerabilidad_{0}_{1}.pdf".format(patient.nif, date_str)
            filepath = os.path.join(lopd_dir,filename)

            consent = LOPDConsents(paciente=patient, company=company)
            with open(filepath, 'wb+') as pdf_file :
                filepath = os.path.join(lopd_dir, filename )
                pdf_content = HTML(string=html_template).write_pdf()
                pdf_file.write(pdf_content)
                consent.document.save(filename, File(pdf_file), save=True)
                consent.save()

            response = HttpResponse(pdf_content, content_type="application/pdf")
            response['Content-Disposition'] = 'filename="{0}"'.format(filename)
            response['Content-Transfer-Encoding']= 'binary'
            return response

    return HttpResponse(response)


@csrf_exempt
def patient_api_get_patients(request):
    """
    API endpoint to get patients for the company with uuid = POST.API_KEY.
    """
    try:
        if request.method == "POST":
            api_key = request.POST.get("api-key", None)
            if api_key is None:
                return JsonResponse({"error": "API_KEY is required"}, status=400)

            company = Company.objects.filter(uuid=api_key).first()
            if company is None:
                return JsonResponse({"error": "Invalid API_KEY"}, status=404)

            days_ago = int(request.POST.get("days_ago", 1))


            users_in_company = company.users.all()
            users_in_company = User.objects.filter(pk__in=users_in_company) | User.objects.filter(pk = company.manager.id)
            patients_list = Pacientes.objects.filter(id_user__in=users_in_company, created_at__gte=datetime.now() - timedelta(days=days_ago)) | Pacientes.objects.filter(id_user__in=users_in_company, created_at__gte=datetime.now() - timedelta(days=days_ago))
            patients_list = patients_list.filter(email__isnull=False).distinct()
            patients_data = [patient.toJSON() for patient in patients_list]

            return JsonResponse({"patients": patients_data}, status=200)
    except Exception as e:
        print(show_exc(e))
        return JsonResponse({"error": "An error occurred"}, status=500)
