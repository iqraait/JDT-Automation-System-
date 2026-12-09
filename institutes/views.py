import os
import zipfile
from io import BytesIO
from django.conf import settings
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.http import HttpResponse, JsonResponse
from django.contrib.auth import authenticate, login,logout
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.mail import send_mail
from django.core.files.storage import FileSystemStorage
from academics.models import (
    Course, FormField, FormSection, CourseCategory, CourseSubCategory, ApplicationFeeType,
    ExamSubject, Class, Subject, NoticeBoard, Timetable, AcademicResult, StudentDocument,
    ClassYear, FeeCategoryMaster, FeeType, FeeStructure, FeeHead, StudentFeePayment, QualifyingExam,
    FeeRefundRequest, FeeRefundRequestItem
)
from applications.models import Application, ApplicationFieldValue, FeeCategory, Admission, TrashedStudent
from .models import Institute, AcademicYear, log_activity
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import inch
from django.db.models import Q
from django.core.paginator import Paginator
from django.http import HttpResponse
from openpyxl import Workbook, load_workbook
from openpyxl.utils import get_column_letter
import json
import datetime
from django.utils import timezone
from core.utils import generate_application_pdf
from django.core.exceptions import ObjectDoesNotExist


User = get_user_model()


def get_course_form(course):
    """Safely return course.form or None if Course has no ApplicationForm attached."""
    if not course:
        return None
    try:
        return course.form
    except (ObjectDoesNotExist, AttributeError):
        return None



def get_current_institute(request):
    """
    Helper function to retrieve the active institute for the logged-in user.
    Respects active_institute_id stored in session when switching institutes.
    Falls back to request.user.institute or Institute.objects.first().
    """
    if not hasattr(request, 'user') or not request.user.is_authenticated:
        return None
    if hasattr(request.user, 'get_active_institute'):
        inst = request.user.get_active_institute(request)
        if inst:
            return inst
    inst = getattr(request.user, 'institute', None)
    if not inst and (getattr(request.user, 'is_staff', False) or getattr(request.user, 'is_superuser', False)):
        from .models import Institute
        inst = Institute.objects.first()
    return inst




# =========================
# EMAIL CONFIGURATION (SMTP)
# =========================
# Please update your SMTP settings in settings.py or here
# You can use Gmail, Outlook, or any other SMTP provider.
# Example for Gmail:
# EMAIL_HOST = 'smtp.gmail.com'
# EMAIL_PORT = 587
# EMAIL_USE_TLS = True
# EMAIL_HOST_USER = 'your-email@gmail.com'
# EMAIL_HOST_PASSWORD = 'your-app-password'

from django.template.loader import render_to_string
from django.utils.html import strip_tags

def send_admission_email(admission):
    """Sends a selection/admission memo to the student email."""
    try:
        student = admission.application.student
        subject = f"Admission Selected - {admission.application.course.name}"
        
        # REQUIREMENT: Domain Integration & IP Fallback
        domain = settings.ALLOWED_HOSTS[0] if settings.ALLOWED_HOSTS and settings.ALLOWED_HOSTS[0] != '*' else '15.207.187.228'
        protocol = 'https' if 'jdtislam' in domain else 'http'
        # If accessing via IP or localhost, include the :8000 port
        port = ':8000' if not 'jdtislam' in domain or '127.0.0.1' in domain else ''
        login_url = f"{protocol}://{domain}{port}/accounts/login/"
        
        html_message = render_to_string('emails/status_update.html', {
            'student_name': student.first_name or student.username,
            'course_name': admission.application.course.name,
            'status_display': 'Selected for Admission',
            'status_slug': 'selected',
            'remarks': f"Registered Number: {admission.register_number}",
            'login_url': login_url
        })
        plain_message = strip_tags(html_message)
        
        send_mail(
            subject, 
            plain_message, 
            settings.EMAIL_HOST_USER, 
            [student.email], 
            html_message=html_message,
            fail_silently=True
        )
    except Exception as e:
        print(f"Email failed: {e}")

def send_status_email(application, new_status):
    """Sends a professional HTML status update email to the student."""
    try:
        student = application.student
        if not student or not student.email:
            print(f"Skipping email for Application #{application.id}: No student email found.")
            return
        
        status_map = {'pending': 'Under Audit', 'selected': 'Verified', 'rejected': 'Rejected', 'hold': 'On Hold'}
        status_display = status_map.get(new_status, str(new_status).title())
        
        subject = f"Update: Application for {application.course.name} is {status_display}"
        
        # Use a safe fallback for the login URL
        try:
            domain = settings.ALLOWED_HOSTS[0] if settings.ALLOWED_HOSTS else '127.0.0.1'
        except:
            domain = '127.0.0.1'
            
        # REQUIREMENT: Domain Integration & IP Fallback
        protocol = 'https' if 'jdtislam' in domain else 'http'
        port = ':8000' if not 'jdtislam' in domain or '127.0.0.1' in domain else ''
        login_url = f"{protocol}://{domain}{port}/accounts/login/"
        
        html_message = render_to_string('emails/status_update.html', {
            'student_name': student.first_name or student.username,
            'course_name': application.course.name if application.course else "Course",
            'status_display': status_display,
            'status_slug': new_status,
            'remarks': application.remarks or "",
            'login_url': login_url
        })
        plain_message = strip_tags(html_message)
        
        send_mail(
            subject, 
            plain_message, 
            settings.EMAIL_HOST_USER, 
            [student.email], 
            html_message=html_message,
            fail_silently=False  # Changed to False to see errors
        )
        print(f"Status email sent to {student.email} for Application #{application.id}")
    except Exception as e:
        print(f"CRITICAL: Status email failed for App #{application.id}: {e}")

def send_admission_status_email(admission, new_status):
    """Sends a professional HTML status update email for already admitted students."""
    try:
        student = admission.application.student
        if not student.email: return
        
        status_map = dict(Admission.ADMISSION_STATUS)
        status_display = status_map.get(new_status, new_status)
        
        subject = f"Student Record Alert: {status_display}"
        # REQUIREMENT: Domain Integration & IP Fallback
        domain = settings.ALLOWED_HOSTS[0] if settings.ALLOWED_HOSTS and settings.ALLOWED_HOSTS[0] != '*' else '15.207.187.228'
        protocol = 'https' if 'jdtislam' in domain else 'http'
        port = ':8000' if not 'jdtislam' in domain or '127.0.0.1' in domain else ''
        login_url = f"{protocol}://{domain}{port}/accounts/login/"
        
        html_message = render_to_string('emails/status_update.html', {
            'student_name': student.first_name or student.username,
            'course_name': admission.application.course.name,
            'status_display': status_display,
            'status_slug': new_status if new_status != 'active' else 'selected',
            'remarks': admission.status_reason,
            'login_url': login_url
        })
        plain_message = strip_tags(html_message)
        
        send_mail(
            subject, 
            plain_message, 
            settings.EMAIL_HOST_USER, 
            [student.email], 
            html_message=html_message,
            fail_silently=True
        )
    except Exception as e:
        print(f"Admission status email failed: {e}")


# =========================
# HELPER FOR ALLOTMENT MEMO
# =========================
def get_allotment_memo_defaults(app):
    dob = None
    place = None
    place_fields = ['district', 'city', 'place', 'address', 'location']
    
    for fv in app.field_values.all():
        label = (fv.field.label if fv.field else fv.field_label or "").lower()
        if ('dob' in label or 'date of birth' in label) and not dob:
            dob = fv.value
        for pf in place_fields:
            if pf in label and not place:
                place = fv.value
                break
                
    app_no = None
    if getattr(app, 'application_no', None):
        app_no = str(app.application_no).strip()
    elif getattr(app, 'form_no', None):
        app_no = str(app.form_no).strip()
        
    if not app_no:
        exact_app_labels = [
            'application number', 'application no', 'application no.', 
            'application form no', 'application form number', 'application id',
            'form number', 'form no', 'form no.', 'app no', 'app no.', 'app number'
        ]
        excluded_words = ['fee', 'date', 'status', 'mode', 'type', 'category', 'quota', 'receipt', 'code', 'photo', 'sign', 'certificate']
        for fv in app.field_values.all():
            lbl = (fv.field.label if fv.field else fv.field_label or "").lower().strip()
            val_str = str(fv.value or "").strip()
            if not val_str:
                continue
            if any(lbl == pref or lbl.startswith(f"{pref}:") for pref in exact_app_labels):
                app_no = val_str
                break
            elif ('application' in lbl or 'form no' in lbl or 'app no' in lbl) and not any(ex in lbl for ex in excluded_words):
                if len(val_str) < 30:
                    app_no = val_str
                    break

    if not app_no:
        admission = Admission.objects.filter(application=app).first()
        if admission and admission.registration_id:
            app_no = str(admission.registration_id).strip()
        else:
            app_no = f"{app.id:04d}" if app and app.id else ""

    admission = Admission.objects.filter(application=app).first()
    quota_val = None
    if admission and admission.admission_quota:
        quota_val = admission.admission_quota
    else:
        for fv in app.field_values.all():
            lbl = (fv.field.label if fv.field else fv.field_label or "").lower()
            if 'quota' in lbl or 'category' in lbl:
                quota_val = fv.value
                break
    if not quota_val:
        if app.course and app.course.category:
            quota_val = app.course.category.name
        else:
            quota_val = 'Management'

    return {
        'app_no': app_no,
        'student_name': get_student_name(app),
        'dob': dob or 'N/A',
        'place': place or 'N/A',
        'quota': quota_val,
    }


# =========================
# ADMISSION LIST
# =========================
@login_required
def admission_list(request):
    institute = get_current_institute(request)
    
    # Only "Selected" applications
    applications = Application.objects.filter(institute=institute, status='selected').select_related(
        'student', 'course', 'academic_year', 'course__category'
    ).order_by('-id')
    
    # Filters
    form_id = request.GET.get('form_id', '').strip()
    name = request.GET.get('name', '').strip()
    q = request.GET.get('q', '').strip()
    admission_year = request.GET.get('year')
    course_id = request.GET.get('course_id')
    status_filter = request.GET.get('status')
    
    from django.db.models import Q
    if q:
        q_filter = (
            Q(student__first_name__icontains=q) |
            Q(student__last_name__icontains=q) |
            Q(student__username__icontains=q) |
            Q(admission__registration_id__icontains=q) |
            Q(admission__register_number__icontains=q)
        )
        clean_q = q.upper().replace('APP-', '').strip()
        if clean_q.isdigit():
            q_filter |= Q(id=int(clean_q))
        applications = applications.filter(q_filter)

    if form_id:
        f_clean = form_id.strip()
        f_filter = (
            Q(admission__registration_id__icontains=f_clean) |
            Q(admission__register_number__icontains=f_clean) |
            Q(student__username__icontains=f_clean) |
            Q(student__first_name__icontains=f_clean) |
            Q(student__last_name__icontains=f_clean)
        )
        clean_f = f_clean.upper().replace('APP-', '').strip()
        if clean_f.isdigit():
            f_filter |= Q(id=int(clean_f))
        applications = applications.filter(f_filter)
        
    if admission_year:
        applications = applications.filter(academic_year_id=admission_year)

    if course_id:
        applications = applications.filter(course_id=course_id)

    if status_filter == 'enrolled':
        applications = applications.filter(admission__isnull=False)
    elif status_filter == 'pending':
        applications = applications.filter(admission__isnull=True)

    if name:
        name_clean = name.strip()
        applications = applications.filter(
            Q(student__first_name__icontains=name_clean) |
            Q(student__last_name__icontains=name_clean) |
            Q(student__username__icontains=name_clean) |
            Q(admission__registration_id__icontains=name_clean) |
            Q(admission__register_number__icontains=name_clean)
        )

    # Get active academic years related to selected institute
    years = AcademicYear.objects.filter(institute=institute, is_active=True)
    courses = Course.objects.filter(institute=institute)

    # Paginate Applications QuerySet FIRST
    from django.core.paginator import Paginator
    paginator = Paginator(applications, 50)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    # Fetch page objects and prefetch field_values ONLY for these page items (max 20)
    page_app_ids = [app.id for app in page_obj.object_list]
    page_apps_qs = Application.objects.filter(id__in=page_app_ids).select_related(
        'student', 'course', 'academic_year', 'course__category'
    ).prefetch_related(
        'field_values', 'field_values__field', 'field_values__field__section', 'admission'
    )
    page_apps_dict = {app.id: app for app in page_apps_qs}

    # Calculate ranks for displayed applications without hitting SQLite limits (chunk_size=400)
    course_year_groups = set()
    for app in page_obj.object_list:
        if app.course_id and app.academic_year_id:
            course_year_groups.add((app.course_id, app.academic_year_id))
            
    rank_map = {}
    for cid, ayid in course_year_groups:
        group_app_ids = list(Application.objects.filter(
            institute=institute,
            status='selected',
            payment__status='success',
            course_id=cid,
            academic_year_id=ayid
        ).values_list('id', flat=True))

        ranked_list = []
        chunk_size = 400
        for i in range(0, len(group_app_ids), chunk_size):
            chunk_ids = group_app_ids[i:i + chunk_size]
            group_apps = Application.objects.filter(id__in=chunk_ids).select_related(
                'student', 'course', 'academic_year'
            ).prefetch_related(
                'field_values', 'field_values__field', 'field_values__field__section'
            )
            for g_app in group_apps:
                total, percentage, main_mark, sub_mark, max_total, qualified_total = calculate_total_and_percentage(g_app)
                ranked_list.append({
                    "app_id": g_app.id,
                    "percentage": percentage,
                    "main_mark": main_mark,
                    "sub_mark": sub_mark
                })

        ranked_list.sort(key=lambda x: (x['percentage'], x['main_mark'], x['sub_mark']), reverse=True)
        for idx, item in enumerate(ranked_list, start=1):
            rank_map[item['app_id']] = idx

    processed_apps = []
    for app_item in page_obj.object_list:
        app = page_apps_dict.get(app_item.id, app_item)
        std_name = get_student_name(app)
            
        memo_def = get_allotment_memo_defaults(app)

        processed_apps.append({
            "form_no": app.id,
            "name": std_name,
            "student_first_name": std_name,
            "course": app.course,
            "academic_year": app.academic_year,
            "status": app.status,
            "is_registered": hasattr(app, 'admission'),
            "category": app.course.category.name if (app.course and app.course.category) else "Uncategorized",
            "rank": rank_map.get(app.id, 'N/A'),
            "app_no": memo_def['app_no'],
            "dob": memo_def['dob'],
            "place": memo_def['place'],
            "quota": memo_def['quota'],
        })

    # Wrap processed apps into a paginator page object structure for the template
    page_obj.object_list = processed_apps

    return render(request, 'institute/admission_list.html', {
        'applications': page_obj,
        'page_obj': page_obj,
        'years': years,
        'courses': courses,
        'selected_year': admission_year,
        'selected_course_id': course_id,
        'selected_status': status_filter,
        'selected_name': name,
        'selected_form_id': form_id
    })


# =========================
# ALLOTMENT MEMO
# =========================
def format_time_am_pm(time_str):
    if not time_str:
        return '10:00 AM'
    time_str = str(time_str).strip()
    if 'AM' in time_str.upper() or 'PM' in time_str.upper():
        return time_str
    try:
        from datetime import datetime
        dt = datetime.strptime(time_str, "%H:%M")
        return dt.strftime("%I:%M %p")
    except ValueError:
        try:
            from datetime import datetime
            dt = datetime.strptime(time_str, "%H:%M:%S")
            return dt.strftime("%I:%M %p")
        except ValueError:
            return time_str

@login_required
def generate_allotment_memo(request, app_id):
    app = get_object_or_404(Application, id=app_id)
    institute = get_current_institute(request)
    
    include_bank = request.GET.get('include_bank_details') in ['on', 'true', '1']
    memo_def = get_allotment_memo_defaults(app)
    
    context = {
        'phase_no': request.GET.get('phase_no', '1st Allotment'),
        'allotment_date': request.GET.get('allotment_date'),
        'app_no': request.GET.get('app_no') or memo_def['app_no'],
        'student_name': request.GET.get('student_name') or memo_def['student_name'],
        'dob': request.GET.get('dob') or memo_def['dob'],
        'quota': request.GET.get('quota') or memo_def['quota'],
        'place': request.GET.get('place') or memo_def['place'],
        'rank': request.GET.get('rank', ''),
        'reporting_time': format_time_am_pm(request.GET.get('reporting_time', '10:00 AM')),
        'report_from': request.GET.get('report_from'),
        'report_to': request.GET.get('report_to'),
        'fee_details': request.GET.get('fee_details', ''),
        'include_bank_details': include_bank,
        'bank_name': request.GET.get('bank_name', 'Punjab National Bank'),
        'account_no': request.GET.get('account_no', '4909001300014441'),
        'ifsc_code': request.GET.get('ifsc_code', 'PUNB0788500'),
        'branch_name': request.GET.get('branch_name', 'Vellimadukunnu'),
        'app': app,
        'institute': institute,
    }
    
    return render(request, 'institute/allotment_memo.html', context)


@login_required
def send_allotment_memo_email(request, app_id):
    import io
    from django.core.mail import EmailMultiAlternatives
    from django.template.loader import render_to_string
    from core.utils import generate_allotment_memo_pdf

    institute = get_current_institute(request)
    app = get_object_or_404(Application, id=app_id, institute=institute)
    student_email = app.student.email if app.student else None
    
    if not student_email:
        messages.error(request, "Student does not have a registered email address.")
        return redirect(request.META.get('HTTP_REFERER', '/institute/admission/'))

    include_bank = request.GET.get('include_bank_details') in ['on', 'true', '1']
    memo_def = get_allotment_memo_defaults(app)

    context = {
        'phase_no': request.GET.get('phase_no', '1st Allotment'),
        'allotment_date': request.GET.get('allotment_date'),
        'app_no': request.GET.get('app_no') or memo_def['app_no'],
        'student_name': request.GET.get('student_name') or memo_def['student_name'],
        'dob': request.GET.get('dob') or memo_def['dob'],
        'quota': request.GET.get('quota') or memo_def['quota'],
        'place': request.GET.get('place') or memo_def['place'],
        'rank': request.GET.get('rank', ''),
        'reporting_time': format_time_am_pm(request.GET.get('reporting_time', '10:00 AM')),
        'report_from': request.GET.get('report_from'),
        'report_to': request.GET.get('report_to'),
        'fee_details': request.GET.get('fee_details', ''),
        'include_bank_details': include_bank,
        'bank_name': request.GET.get('bank_name', 'Punjab National Bank'),
        'account_no': request.GET.get('account_no', '4909001300014441'),
        'ifsc_code': request.GET.get('ifsc_code', 'PUNB0788500'),
        'branch_name': request.GET.get('branch_name', 'Vellimadukunnu'),
        'app': app,
        'institute': institute or request.user.institute,
        'is_email': True,
    }

    student_display_name = context['student_name'] or app.display_name
    inst_name = (institute.name if institute else (request.user.institute.name if hasattr(request.user, 'institute') else "Institution"))
    subject = f"Official Allotment Memo - {student_display_name} ({app.course.name if app.course else ''})"
    safe_name = "".join(c for c in student_display_name if c.isalnum() or c in (' ', '_', '-')).strip().replace(' ', '_')
    pdf_filename = f"Allotment_Memo_{app.id}_{safe_name}.pdf"

    # Generate printable PDF allotment memo
    pdf_buffer = io.BytesIO()
    generate_allotment_memo_pdf(context, pdf_buffer)
    pdf_data = pdf_buffer.getvalue()
    pdf_buffer.close()

    email_body = (
        f"Dear {student_display_name},\n\n"
        f"Congratulations! Please find attached your official Allotment Memo (PDF) for admission to "
        f"{app.course.name if app.course else 'the selected course'} at {inst_name}.\n\n"
        f"Instructions:\n"
        f"1. Please download and print the attached PDF document ({pdf_filename}) - 2 copies required.\n"
        f"2. Bring the printed Allotment Memo and all required original certificates when reporting.\n"
        f"3. Reporting Time: {context.get('reporting_time', '10:00 AM')}\n\n"
        f"Regards,\n"
        f"{inst_name}"
    )

    try:
        msg = EmailMultiAlternatives(
            subject=subject,
            body=email_body,
            from_email=settings.DEFAULT_FROM_EMAIL or None,
            to=[student_email]
        )
        html_email = render_to_string('emails/allotment_memo_email.html', {
            'student_name': student_display_name,
            'course_name': app.course.name if app.course else '',
            'institute_name': inst_name,
            'report_from': context.get('report_from'),
            'report_to': context.get('report_to'),
            'reporting_time': context.get('reporting_time'),
            'pdf_filename': pdf_filename,
        })
        msg.attach_alternative(html_email, "text/html")
        msg.attach(pdf_filename, pdf_data, "application/pdf")
        msg.send()
        messages.success(request, f"Allotment Memo PDF successfully emailed to {student_email}")
    except Exception as e:
        messages.error(request, f"Failed to send email: {str(e)}")

    return redirect(request.META.get('HTTP_REFERER', '/institute/admission/'))


@login_required
def download_allotment_memo_pdf(request, app_id):
    """Generates and serves the Allotment Memo PDF for direct download."""
    import io
    from django.http import HttpResponse
    from core.utils import generate_allotment_memo_pdf

    institute = get_current_institute(request)
    app = get_object_or_404(Application, id=app_id, institute=institute)
    include_bank = request.GET.get('include_bank_details') in ['on', 'true', '1']
    memo_def = get_allotment_memo_defaults(app)

    context = {
        'phase_no': request.GET.get('phase_no', '1st Allotment'),
        'allotment_date': request.GET.get('allotment_date'),
        'app_no': request.GET.get('app_no') or memo_def['app_no'],
        'student_name': request.GET.get('student_name') or memo_def['student_name'],
        'dob': request.GET.get('dob') or memo_def['dob'],
        'quota': request.GET.get('quota') or memo_def['quota'],
        'place': request.GET.get('place') or memo_def['place'],
        'rank': request.GET.get('rank', ''),
        'reporting_time': format_time_am_pm(request.GET.get('reporting_time', '10:00 AM')),
        'report_from': request.GET.get('report_from'),
        'report_to': request.GET.get('report_to'),
        'fee_details': request.GET.get('fee_details', ''),
        'include_bank_details': include_bank,
        'bank_name': request.GET.get('bank_name', 'Punjab National Bank'),
        'account_no': request.GET.get('account_no', '4909001300014441'),
        'ifsc_code': request.GET.get('ifsc_code', 'PUNB0788500'),
        'branch_name': request.GET.get('branch_name', 'Vellimadukunnu'),
        'app': app,
        'institute': institute or request.user.institute,
    }

    pdf_buffer = io.BytesIO()
    generate_allotment_memo_pdf(context, pdf_buffer)
    pdf_content = pdf_buffer.getvalue()
    pdf_buffer.close()

    student_display_name = context['student_name'] or app.display_name
    safe_name = "".join(c for c in student_display_name if c.isalnum() or c in (' ', '_', '-')).strip().replace(' ', '_')
    filename = f"Allotment_Memo_{app.id}_{safe_name}.pdf"

    response = HttpResponse(pdf_content, content_type='application/pdf')
    response['Content-Disposition'] = f'inline; filename="{filename}"'
    return response


# =========================
# REGISTER STUDENT
# =========================
def student_has_active_collections(admission):
    """
    Returns True if any active (non-cancelled) fee collection has been recorded
    against this Admission (excluding synthetic rollover demand placeholders).
    """
    if not admission:
        return False
    return StudentFeePayment.objects.filter(
        admission=admission,
        is_cancelled=False
    ).exclude(reference_no='ROLLOVER-DEMAND').filter(
        Q(amount_paid__gt=0) | Q(fine_paid__gt=0)
    ).exists()


def _is_locked_profile_field_label(label):
    """
    Identifies dynamic form fields corresponding to admission number,
    fee category, class/class year, or course that are restricted for
    institute users once fee collection has started.
    """
    clean_lbl = (label or '').lower().replace('*', '').strip()
    if not clean_lbl:
        return False
    locked_keywords = [
        "registration", "reg id", "reg_id", "admission no", "admission number",
        "fee category", "assign student to class", "assigned class", "class year", "semester",
    ]
    if any(k in clean_lbl for k in locked_keywords):
        return True
    if clean_lbl in ["class", "course", "assigned course"]:
        return True
    return False


@login_required
def register_student(request, app_id):
    app = get_object_or_404(Application, id=app_id)
    course = app.course
    existing_adm = Admission.objects.filter(application=app).first()
    is_collection_locked = bool(
        existing_adm and not request.user.is_superuser and student_has_active_collections(existing_adm)
    )
    
    if request.method == 'POST':
        # 1. Save Admission Record
        registration_id = existing_adm.registration_id if is_collection_locked else request.POST.get('registration_id')
        student_email = request.POST.get('student_email')
        date_of_join = request.POST.get('date_of_join')
        admission_quota = request.POST.get('admission_quota', 'Merit')
        fee_cat_id = (str(existing_adm.assigned_fee_category_id) if existing_adm.assigned_fee_category_id else None) if is_collection_locked else request.POST.get('fee_category_id')
        joining_period_id = request.POST.get('joining_period_id')
        calculated_fee = request.POST.get('calculated_fee')
        
        # Update student email if changed
        if student_email and app.student.email != student_email:
            app.student.email = student_email
            app.student.save()
        discount_amount = request.POST.get('discount_amount', 0) or 0
        discount_reason = request.POST.get('discount_reason')
        final_fee = request.POST.get('final_fee')
        selected_course_id = request.POST.get('course_id')
        
        if is_collection_locked:
            course = existing_adm.selected_course or app.course
        elif selected_course_id:
            course = get_object_or_404(Course, id=selected_course_id)
            if app.course != course:
                app.course = course
                app.save()
        
        # Guardian
        care_of = request.POST.get('care_of', '') or ''
        guardian_name = request.POST.get('guardian_name', '') or ''
        guardian_mobile = request.POST.get('guardian_mobile', '') or ''
        relationship = request.POST.get('relationship', '') or ''
        guardian_address = request.POST.get('guardian_address', '') or ''
        
        inst = app.institute or get_current_institute(request)
        if registration_id and not is_collection_locked:
            reg_id = str(registration_id).strip()
            if Admission.objects.filter(
                Q(application__institute=inst) | Q(selected_course__institute=inst),
                registration_id__iexact=reg_id
            ).exclude(application=app).exists():
                messages.error(request, f"Admission number '{reg_id}' already exists in this institute.")
                return redirect(request.path)

        # Fix: Convert date string to date object
        doj_obj = datetime.datetime.strptime(date_of_join, '%Y-%m-%d').date() if date_of_join else datetime.date.today()

        if is_collection_locked:
            fee_cat_master = existing_adm.assigned_fee_category
            app_fee_cat = existing_adm.fee_category
        else:
            fee_cat_master = None
            app_fee_cat = None
            if fee_cat_id:
                fee_cat_master = FeeCategoryMaster.objects.filter(id=fee_cat_id).first()
                if fee_cat_master:
                    app_fee_cat = FeeCategory.objects.filter(course=course, name__iexact=fee_cat_master.name).first()

        # Check if Admission already exists
        adm = existing_adm
        if adm:
            # Update existing Admission record
            if not is_collection_locked:
                adm.registration_id = registration_id
                adm.selected_course = course
                adm.fee_category = app_fee_cat
                adm.assigned_fee_category = fee_cat_master
                adm.assigned_class_id = request.POST.get('assigned_class_id') if request.POST.get('assigned_class_id') else None
                adm.assigned_class_year_id = request.POST.get('assigned_class_year_id') if request.POST.get('assigned_class_year_id') else None
            adm.admission_quota = admission_quota
            adm.date_of_join = doj_obj
            adm.joining_period_id = joining_period_id if joining_period_id else None
            adm.calculated_fee = calculated_fee if calculated_fee else 0.00
            adm.discount_amount = discount_amount if discount_amount else 0.00
            adm.discount_reason = discount_reason
            adm.final_fee = final_fee if final_fee else 0.00
            adm.care_of = care_of
            adm.guardian_name = guardian_name
            adm.guardian_mobile = guardian_mobile
            adm.relationship = relationship
            adm.guardian_address = guardian_address
            adm.save()
        else:
            # Create new Admission record
            adm = Admission.objects.create(
                application=app,
                registration_id=registration_id,
                admission_quota=admission_quota,
                date_of_join=doj_obj,
                selected_course=course,
                fee_category=app_fee_cat,
                assigned_fee_category=fee_cat_master,
                joining_period_id=joining_period_id if joining_period_id else None,
                calculated_fee=calculated_fee if calculated_fee else 0.00,
                discount_amount=discount_amount if discount_amount else 0.00,
                discount_reason=discount_reason,
                final_fee=final_fee if final_fee else 0.00,
                care_of=care_of,
                guardian_name=guardian_name,
                guardian_mobile=guardian_mobile,
                relationship=relationship,
                guardian_address=guardian_address,
                assigned_class_id=request.POST.get('assigned_class_id') if request.POST.get('assigned_class_id') else None,
                assigned_class_year_id=request.POST.get('assigned_class_year_id') if request.POST.get('assigned_class_year_id') else None
            )

        # 2. Save Dynamic Form Fields
        course_form = get_course_form(course)
        fields = FormField.objects.filter(form=course_form) if course_form else FormField.objects.none()
        for field in fields:
            if is_collection_locked and _is_locked_profile_field_label(field.label):
                continue
            key = f"field_{field.id}"
            if field.field_type == 'file':
                file_obj = request.FILES.get(key)
                if file_obj:
                    # FIX: Use FileSystemStorage to save file on disk
                    from django.core.files.storage import FileSystemStorage
                    fs = FileSystemStorage()
                    filename = fs.save(file_obj.name, file_obj)

                    # Handle potential duplicate values safely
                    val_obj = ApplicationFieldValue.objects.filter(application=app, field=field).first()
                    if not val_obj:
                        val_obj = ApplicationFieldValue.objects.create(
                            application=app, 
                            field=field,
                            field_label=field.label,
                            field_type=field.field_type
                        )
                    
                    val_obj.value = filename
                    val_obj.save()
            else:
                val = request.POST.get(key)
                if val is not None:
                    # FIX: Handle potential duplicate values safely
                    val_qs = ApplicationFieldValue.objects.filter(application=app, field=field)
                    if val_qs.exists():
                        val_qs.update(value=val, field_label=field.label, field_type=field.field_type)
                    else:
                        ApplicationFieldValue.objects.create(
                            application=app, 
                            field=field, 
                            field_label=field.label,
                            field_type=field.field_type,
                            value=val
                        )
        
        # 3. Save Qualifying Exam Marks
        # Only target fields in the 'Qualifying Examination' section
        qe_field = FormField.objects.filter(
            form=course_form, 
            section__name__icontains="Qualifying Examination"
        ).first() if course_form else None
        if qe_field:
            # Delete old marks for this field before re-saving
            ApplicationFieldValue.objects.filter(application=app, field=qe_field, value__contains=":").delete()
            for key in request.POST:
                if key.startswith("subject_"):
                    subject_name = key.replace("subject_", "").strip()
                    marks = request.POST.get(key)
                    max_marks = request.POST.get(f"max_{subject_name}", "100")
                    if marks:
                        # Clean up marks to avoid ".0" if they are integers, otherwise keep decimals
                        try:
                            m_val = float(marks)
                            marks_str = f"{int(m_val)}" if m_val == int(m_val) else f"{m_val}"
                        except:
                            marks_str = marks
                            
                        ApplicationFieldValue.objects.create(
                            application=app,
                            field=qe_field,
                            value=f"{subject_name}:{marks_str}:{max_marks}"
                        )
        
        
        messages.success(request, "this student is registered successfully")
        
        # SEND NOTIFICATION EMAIL
        send_admission_email(adm)
        
        return redirect('student_list')

    # GET Request
    student_name = get_student_name(app)
    
    # Auto-fill Mobile logic
    student_mobile = app.student.mobile_number
    if not student_mobile:
        for v in app.field_values.all():
            lbl = (v.field.label if v.field else v.field_label or "").lower()
            if "phone" in lbl or "mobile" in lbl or "contact" in lbl:
                student_mobile = v.value
                break
    
    # Check if Admission already exists
    adm = Admission.objects.filter(application=app).first()
    
    # Registration ID should be blank so they enter it manually, unless already registered
    registration_id = adm.registration_id if adm else ""
        
    fee_categories = FeeCategoryMaster.objects.filter(is_active=True)
    fee_cats_json = []
    for cat in fee_categories:
        app_fee_cat = FeeCategory.objects.filter(course=course, name__iexact=cat.name).first()
        fee_cats_json.append({
            'id': cat.id, 'name': cat.name, 'total': float(app_fee_cat.total_fee) if app_fee_cat else 0.0, 
            'breakdown': app_fee_cat.breakdown if app_fee_cat else [], 'type': 'semester'
        })
    
    # Fetch Dynamic Fields for the specific course form
    course_form = get_course_form(course)
    form_fields = list(FormField.objects.filter(form=course_form).order_by('section__order', 'order')) if course_form else []
    
    sections = {}
    for f in form_fields:
        if f.section not in sections:
            sections[f.section] = []
        sections[f.section].append(f)
    
    # Fetch existing values for these fields
    field_values_by_id = {}
    field_values_by_label = {}
    for v in app.field_values.all().order_by('id'):
        val_str = str(v.value or "")
        if ":" not in val_str: 
            if v.field_id:
                field_values_by_id[v.field_id] = v.value
            lbl = (v.field.label if v.field else v.field_label or "").lower().replace('*', '').strip()
            if lbl:
                field_values_by_label[lbl] = v.value
    
    adm_record = getattr(app, 'admission', None) or Admission.objects.filter(application=app).first()

    for f in form_fields:
        val = field_values_by_id.get(f.id, "")
        clean_lbl = f.label.lower().replace('*', '').strip()

        if not val or ":" in str(val):
            val = field_values_by_label.get(clean_lbl, "")

        if not val or str(val).lower() in ['none', 'null', 'select', '', '-', 'empty']:
            if any(x in clean_lbl for x in ["guardian mobile", "father mobile", "mother mobile", "parent mobile", "guardian phone", "father phone", "mother phone", "parent phone", "guardian contact", "emergency contact"]):
                val = adm_record.guardian_mobile if adm_record else ""
            elif any(x in clean_lbl for x in ["guardian name", "father name", "mother name", "parent name"]):
                val = adm_record.guardian_name if adm_record else ""
            elif any(x in clean_lbl for x in ["full name", "candidate name", "student name", "first name"]) or clean_lbl == "name":
                val = app.student.first_name if app.student and app.student.first_name else (app.student.username if app.student else "")
            elif any(x in clean_lbl for x in ["mobile", "phone", "contact"]):
                val = app.student.username if app.student and app.student.username else (app.student.mobile_number if app.student else "")
                if not val and adm_record:
                    val = adm_record.guardian_mobile
            elif "email" in clean_lbl:
                val = app.student.email if app.student and app.student.email else ""
            elif any(x in clean_lbl for x in ["registration", "reg id", "reg_id", "admission no"]):
                val = adm_record.registration_id if adm_record else ""
            elif any(x in clean_lbl for x in ["date of join", "joining date", "doj"]):
                val = str(adm_record.date_of_join) if (adm_record and adm_record.date_of_join) else ""
            elif any(x in clean_lbl for x in ["admission quota", "quota"]):
                val = adm_record.admission_quota if adm_record else ""

        if not val or str(val).lower() in ['none', 'null', 'select', '', '-', 'empty']:
            val = ""

        f.current_value = val
        f.value = val  # Support templates using .value or .current_value
        f.is_locked = bool(is_collection_locked and _is_locked_profile_field_label(f.label))

    # Fetch marks for display
    subjects = []
    latest_subjects = {}
    for v in app.field_values.all().order_by('-id'):
        label_lower = (v.field.label if v.field else v.field_label or "").lower()
        section_lower = (v.field.section.name if v.field and v.field.section else v.field_label or "").lower()
        is_qual_field = any(x in label_lower or x in section_lower for x in ["mark", "subject", "qualify", "exam"])
        if v.value and ":" in str(v.value) and is_qual_field and not getattr(v.field, 'is_photo', False) and not getattr(v.field, 'is_signature', False):
            parts = str(v.value).split(":")
            if len(parts) >= 2:
                name = parts[0].strip()
                marks = parts[1].strip()
                max_marks = parts[2].strip() if len(parts) >= 3 else "100"
                if name not in latest_subjects:
                    latest_subjects[name] = {'marks': marks, 'max': max_marks}
    for name, data in latest_subjects.items():
        subjects.append({"name": name, "marks": data['marks'], "max": data['max']})
        
    subjects.reverse()

    # Get subcategories (labels) for the course category
    subcategories = course.category.subcategories.all() if course.category else []

    return render(request, 'institute/register_student.html', {
        'app': app,
        'adm': adm,
        'student_name': student_name,
        'registration_id': registration_id,
        'fee_categories': fee_categories,
        'fee_cats_json': json.dumps(fee_cats_json),
        'sections': sections,
        'subjects': subjects,
        'subcategories': subcategories,
        'student_mobile': student_mobile,
        'academic_years': AcademicYear.objects.filter(institute=app.institute),
        'courses': Course.objects.filter(institute=app.institute),
        'is_collection_locked': is_collection_locked,
    })


from django.http import JsonResponse

# ✅ AJAX: LOAD SUBCATEGORIES
def load_subcategories(request):
    course_id = request.GET.get('course_id')
    if not course_id:
        return JsonResponse([], safe=False)
    subcategories = CourseSubCategory.objects.filter(category__courses__id=course_id)
    data = [{'id': s.id, 'name': s.name} for s in subcategories]
    return JsonResponse(data, safe=False)


# ✅ AJAX: LOAD CLASSES
def load_classes(request):
    course_id = request.GET.get('course_id')
    academic_year_id = request.GET.get('academic_year_id')
    period_id = request.GET.get('period_id')
    category_id = request.GET.get('category_id') # New filter
    
    classes = Class.objects.filter(institute=get_current_institute(request))
    
    if course_id:
        classes = classes.filter(course_id=course_id)
    
    # Optional filters: If these exist on the class, they should match. 
    # But if the class has NO year/period assigned, it should still show up.
    # OR, if we want to show all classes for the course regardless of year/period for flexibility:
    
    # For now, let's keep it course-focused as requested by the user to "show my classes"
    # if academic_year_id:
    #     classes = classes.filter(academic_year_id=academic_year_id)
    # if period_id:
    #     classes = classes.filter(period_id=period_id)
        
    data = [{'id': c.id, 'name': c.name} for c in classes]
    return JsonResponse(data, safe=False)


# ✅ AJAX: LOAD CLASS YEARS
def load_class_years(request):
    class_id = request.GET.get('class_id')
    if not class_id:
        return JsonResponse([], safe=False)
    class_years = ClassYear.objects.filter(class_obj_id=class_id, is_active=True)
    data = [{'id': cy.id, 'name': cy.name} for cy in class_years]
    return JsonResponse(data, safe=False)


# ✅ AJAX: LOAD FEE CATEGORIES
def load_fee_categories(request):
    course_id = request.GET.get('course_id')
    if not course_id:
        return JsonResponse([], safe=False)
    course = get_object_or_404(Course, id=course_id)
    masters = FeeCategoryMaster.objects.filter(is_active=True)
    data = []
    for m in masters:
        app_cat = FeeCategory.objects.filter(course=course, name__iexact=m.name).first()
        data.append({
            'id': m.id,
            'name': m.name,
            'total_fee': float(app_cat.total_fee) if app_cat else 0.0,
            'breakdown': app_cat.breakdown if app_cat else []
        })
    return JsonResponse(data, safe=False)


# ✅ AJAX: LOAD FORM FIELDS
def load_form_fields(request):
    course_id = request.GET.get('course_id')
    if not course_id:
        return JsonResponse([], safe=False)
    course = get_object_or_404(Course, id=course_id)
    fields = FormField.objects.filter(form=course.form).order_by('section__order', 'order')
    
    data = []
    for f in fields:
        data.append({
            'id': f.id,
            'label': f.label,
            'type': f.field_type,
            'required': f.required,
            'section': f.section.name if f.section else 'General Info',
            'options': [{'value': o.value, 'text': o.display_text} for o in f.options.all()] if f.field_type == 'select' else []
        })
    return JsonResponse(data, safe=False)


def load_exam_subjects(request):
    exam_id = request.GET.get('exam_id')
    if not exam_id:
        return JsonResponse([], safe=False)
        
    # Find the QualifyingExam object
    exam_obj = None
    if str(exam_id).isdigit():
        exam_obj = QualifyingExam.objects.filter(id=exam_id).first()
    
    if not exam_obj:
        # Try finding by name if it's not a numeric ID
        exam_obj = QualifyingExam.objects.filter(name__iexact=exam_id).first()

    if not exam_obj:
        return JsonResponse([], safe=False)
        
    subjects_data = []
    for sub in ExamSubject.objects.filter(exam=exam_obj):
        subjects_data.append({
            'exam_id': exam_obj.id,
            'exam_name': exam_obj.name,
            'subject_id': sub.id,
            'subject_name': sub.name,
            'max_marks': sub.max_marks,
            'pass_mark': sub.pass_mark
        })
            
    return JsonResponse(subjects_data, safe=False)


# =========================
# MANUAL REGISTRATION
# =========================
@login_required
def register_manual(request):
    if request.method == 'POST':
        # 1. Create a dummy / actual Student User
        student_name = request.POST.get('student_name')
        mobile = request.POST.get('mobile')
        email = request.POST.get('email')
        
        # Check if user exists
        user, created = User.objects.get_or_create(
            username=mobile,
            defaults={
                'email': email,
                'role': 'student',
                'first_name': student_name
            }
        )
        if created:
            user.set_password('jdt123') # Default password
            user.save()

        institute = get_current_institute(request)
        registration_id = request.POST.get('registration_id')
        if registration_id:
            reg_id = str(registration_id).strip()
            if Admission.objects.filter(
                Q(application__institute=institute) | Q(selected_course__institute=institute),
                registration_id__iexact=reg_id
            ).exists():
                messages.error(request, f"Admission number '{reg_id}' already exists in this institute. Please use a unique ID.")
                return redirect('register_manual')

        gender = request.POST.get('gender', '').strip()
        date_of_birth = request.POST.get('date_of_birth', '').strip()
        religion = request.POST.get('religion', '').strip()
        aadhaar_no = request.POST.get('aadhaar_no', '').strip()

        # 2. Create Application
        course_id = request.POST.get('course_id')
        academic_year_id = request.POST.get('academic_year_id')
        
        application = Application.objects.create(
            student=user,
            institute=institute,
            academic_year_id=academic_year_id,
            course_id=course_id,
            status='selected' # Manual registration usually means they are already selected
        )

        # Save standard field values for manual entry
        manual_snapshots = [
            ("Full Name", student_name),
            ("Mobile Number", mobile),
            ("Email Address", email),
            ("Gender", gender),
            ("Date of birth", date_of_birth),
            ("Religion", religion),
            ("Aadhaar No.", aadhaar_no),
            ("Registration ID", registration_id),
            ("Date of Join", request.POST.get('date_of_join')),
            ("Admission Quota", request.POST.get('admission_quota', 'Merit')),
        ]

        for label, val in manual_snapshots:
            if val:
                matching_form_field = FormField.objects.filter(form__course_id=course_id, label__iexact=label).first()
                ApplicationFieldValue.objects.create(
                    application=application,
                    field=matching_form_field,
                    field_label=matching_form_field.label if matching_form_field else label,
                    field_type=matching_form_field.field_type if matching_form_field else 'text',
                    value=str(val)
                )

        # 3. Save Form Fields (Similar to apply_course)
        fields = FormField.objects.filter(form__course_id=course_id)
        for field in fields:
            if ApplicationFieldValue.objects.filter(application=application, field=field).exists():
                continue
            key = f'field_{field.id}'
            if field.field_type == 'file':
                file_obj = request.FILES.get(key)
                if file_obj:
                    fs = FileSystemStorage()
                    filename = fs.save(file_obj.name, file_obj)
                    ApplicationFieldValue.objects.create(
                        application=application, 
                        field=field,
                        field_label=field.label,
                        field_type=field.field_type,
                        value=filename
                    )
            else:
                value = request.POST.get(key)
                if value:
                    ApplicationFieldValue.objects.create(
                        application=application, 
                        field=field,
                        field_label=field.label,
                        field_type=field.field_type,
                        value=value
                    )

        # 4. Save Subjects for Meriting/Ranking
        # Link subjects to the 'Qualifying Examination' field if it exists
        qe_field = FormField.objects.filter(form__course_id=course_id, section__name__icontains="Qualifying Examination").first()
        if not qe_field:
            qe_field = fields.first()
            
        if qe_field:
            for key in request.POST:
                if key.startswith("subject_"):
                    subject_name = key.replace("subject_", "").strip()
                    marks = request.POST.get(key)
                    if marks:
                        ApplicationFieldValue.objects.create(
                            application=application,
                            field=qe_field, 
                            value=f"{subject_name}:{marks}:100" # Default max 100 for manual entries
                        )

        # 5. Create Admission
        registration_id = request.POST.get('registration_id')
        date_of_join = request.POST.get('date_of_join')
        fee_cat_id = request.POST.get('fee_category_id')
        joining_period_id = request.POST.get('joining_period_id')
        calculated_fee = request.POST.get('calculated_fee')
        discount_amount = request.POST.get('discount_amount', 0) or 0
        discount_reason = request.POST.get('discount_reason')
        final_fee = request.POST.get('final_fee')
        
        admission_quota = request.POST.get('admission_quota', 'Merit')
        care_of = request.POST.get('care_of', '') or ''
        guardian_name = request.POST.get('guardian_name', '') or ''
        guardian_mobile = request.POST.get('guardian_mobile', '') or ''
        relationship = request.POST.get('relationship', '') or ''
        guardian_address = request.POST.get('guardian_address', '') or ''

        # Fix: Convert date string to date object
        doj_obj = datetime.datetime.strptime(date_of_join, '%Y-%m-%d').date() if date_of_join else datetime.date.today()

        fee_cat_master = None
        app_fee_cat = None
        if fee_cat_id:
            fee_cat_master = FeeCategoryMaster.objects.filter(id=fee_cat_id).first()
            if fee_cat_master:
                app_fee_cat = FeeCategory.objects.filter(course_id=course_id, name__iexact=fee_cat_master.name).first()

        adm = Admission.objects.create(
            application=application,
            registration_id=registration_id,
            admission_quota=admission_quota,
            date_of_join=doj_obj,
            selected_course_id=course_id,
            fee_category=app_fee_cat,
            assigned_fee_category=fee_cat_master,
            joining_period_id=joining_period_id if joining_period_id else None,
            assigned_class_id=request.POST.get('assigned_class_id') if request.POST.get('assigned_class_id') else None,
            assigned_class_year_id=request.POST.get('assigned_class_year_id') if request.POST.get('assigned_class_year_id') else None,
            calculated_fee=calculated_fee if calculated_fee else 0.00,
            discount_amount=discount_amount if discount_amount else 0.00,
            discount_reason=discount_reason,
            final_fee=final_fee if final_fee else 0.00,
            care_of=care_of,
            guardian_name=guardian_name,
            guardian_mobile=guardian_mobile,
            relationship=relationship,
            guardian_address=guardian_address
        )

        # Create Payment record with status 'success' for student register & dashboard integration
        Payment.objects.get_or_create(
            application=application,
            defaults={
                'amount': final_fee if final_fee else (app_fee_cat.total_fee if app_fee_cat else 0.00),
                'status': 'success',
                'payment_mode': 'CASH',
                'payment_date': doj_obj
            }
        )
        
        
        messages.success(request, "this student is registered successfully")
        
        # SEND NOTIFICATION EMAIL
        send_admission_email(adm)
        
        return redirect('student_list')
    institutes = [request.user.institute]
    academic_years = AcademicYear.objects.filter(institute=get_current_institute(request), is_active=True)
    courses = Course.objects.filter(institute=get_current_institute(request))
    
    fee_cats = []
    for cat in FeeCategoryMaster.objects.filter(is_active=True):
        fee_cats.append({
            'id': cat.id,
            'name': cat.name,
            'total_fee': 0.0,
            'breakdown': '[]'
        })

    return render(request, 'institute/register_manual.html', {
        'institutes': institutes,
        'academic_years': academic_years,
        'courses': courses,
        'fee_categories': fee_cats,
        # For manual registration, we might need to load form fields via AJAX (already handled in template)
    })


# =========================
# LOGIN & ROOT REDIRECT
# =========================
def root_institute_view(request):
    if request.user.is_authenticated and (getattr(request.user, 'role', '') == 'institute' or hasattr(request.user, 'institute')):
        if hasattr(request.user, 'has_privilege') and request.user.has_privilege('perm_admin_dashboard'):
            return redirect('admin_overall_dashboard')
        return redirect('/institute/dashboard/')
    return redirect('/institute/login/')


def institute_login(request):
    if request.user.is_authenticated and getattr(request.user, 'role', '') == 'institute':
        if hasattr(request.user, 'has_privilege') and request.user.has_privilege('perm_admin_dashboard'):
            return redirect('admin_overall_dashboard')
        return redirect('/institute/dashboard/')

    if request.method == 'POST':
        username = request.POST.get('username')
        password = request.POST.get('password')

        user = authenticate(username=username, password=password)

        if user:

            if user.role != 'institute':
                messages.error(request, "Not an institute account")
                return redirect('/institute/login/')

            if not hasattr(user, 'institute'):
                messages.error(request, "Institute not assigned")
                return redirect('/institute/login/')

            login(request, user)
            if hasattr(user, 'has_privilege') and user.has_privilege('perm_admin_dashboard'):
                return redirect('admin_overall_dashboard')
            return redirect('/institute/dashboard/')

        else:
            messages.error(request, "Invalid Credentials")

    return render(request, 'institute/login.html')


# =========================
# GENERATE PDF
# =========================




# =========================
# DOWNLOAD PDF
# =========================
def download_application_zip(request, app_id):

    application = Application.objects.get(id=app_id)

    # 🔥 Create ZIP in memory
    zip_buffer = BytesIO()

    with zipfile.ZipFile(zip_buffer, 'w') as zip_file:

        # ===== PDF =====
        pdf_buffer = BytesIO()
        generate_application_pdf(application, pdf_buffer)

        pdf_filename = f"application_{application.id}.pdf"
        zip_file.writestr(pdf_filename, pdf_buffer.getvalue())

        # ===== FILES =====
        for v in application.field_values.all():

            if v.field.field_type == "file" and v.value:

                file_path = os.path.join(settings.MEDIA_ROOT, str(v.value))
                if os.path.exists(file_path):
                     with open(file_path, 'rb') as f:
                         filename = os.path.basename(file_path)
                         # Add prefix to distinguish files
                         field_label = v.field.label if v.field else v.field_label
                         label_slug = field_label.replace(" ", "_").lower() if field_label else f"field_{v.id}"
                         zip_file.writestr(f"documents/{label_slug}_{filename}", f.read())


    zip_buffer.seek(0)

    student_name = get_student_name(application).replace(" ", "_")

    response = HttpResponse(zip_buffer.getvalue(), content_type='application/zip')
    response['Content-Disposition'] = f'attachment; filename={student_name}_Form_{application.id}.zip'

    return response


@login_required
def view_application(request, app_id):
    """
    Read-only view for the admission form.
    Accessible by the student who owns it or the institute staff.
    """
    if request.user.role == 'institute':
        # Ensure institute user is only viewing applications for their institute
        application = get_object_or_404(Application, id=app_id, institute=get_current_institute(request))
    else:
        # Students can only view their own applications
        application = get_object_or_404(Application, id=app_id, student=request.user)

    # 1. Fetch ALL field values first to avoid queryset issues
    field_values = list(application.field_values.select_related('field', 'field__section').all())
    
    # Identify photo and signature
    student_photo = None
    student_signature = None
    subject_marks = []
    total_obtained = 0
    total_max = 0

    # 1. Identify Qualifying Exam and Subjects Configuration
    from academics.models import QualifyingExam, ExamSubject
    exam_obj = None
    
    # Step A: Find the examination name from the form values
    exam_name_from_form = None
    for fv in field_values:
        label = (fv.field.label if fv.field else fv.field_label or "").lower()
        if ("exam" in label or "qualifying" in label) and "marks" not in label:
            val = str(fv.value).strip()
            # If it's a choice field, get the display text first
            if fv.field and fv.field.field_type in ['select', 'radio']:
                from academics.models import FieldOption
                opt = FieldOption.objects.filter(field=fv.field, value=val).first()
                if opt:
                    exam_name_from_form = opt.display_text
            
            # Fallback to the raw value if no option found
            if not exam_name_from_form:
                exam_name_from_form = val
            break

    # Step B: Resolve the QualifyingExam object based on the name we found
    subjects_config = {}
    if exam_name_from_form:
        # Try finding by name (this is more reliable than ID which might mismatch with FieldOptions)
        exam_obj = QualifyingExam.objects.filter(name__iexact=exam_name_from_form).first()
        if exam_obj:
            for s in ExamSubject.objects.filter(exam=exam_obj):
                subjects_config[s.name.lower().strip()] = s.max_marks
        
        # Fallback to ID if name lookup fails and it's numeric
        if not exam_obj and exam_name_from_form.isdigit():
            exam_obj = QualifyingExam.objects.filter(id=exam_name_from_form).first()
            if exam_obj:
                for s in ExamSubject.objects.filter(exam=exam_obj):
                    subjects_config[s.name.lower().strip()] = s.max_marks

    # 2. Process ALL field values to extract marks and media (including orphans/mislinked)
    processed_fv_ids = set()
    for fv in field_values:
        label_lower = (fv.field.label if fv.field else fv.field_label or "").lower()
        val_str = str(fv.value or "").strip()
        section_lower = (fv.field.section.name if fv.field and fv.field.section else fv.field_label or "").lower()
        is_qual_field = any(x in label_lower or x in section_lower for x in ["mark", "subject", "qualify", "exam"])

        # Identify subject marks (value containing ':')
        # Broad check: if it has a colon and the second part is numeric, it's likely a mark
        is_mark_format = ":" in val_str and len(val_str.split(":")) >= 2 and is_qual_field
        is_media_field = any(x in label_lower for x in ["photo", "signature", "sign"])
        
        if is_mark_format and not is_media_field:
            try:
                parts = val_str.split(":")
                name = parts[0].strip()
                marks_str = parts[1].strip()
                
                # Verify marks part is numeric
                try:
                    marks_val = float(marks_str)
                    
                    # Dynamic Max Marks Lookup
                    max_val = 100
                    if len(parts) >= 3:
                        try:
                            max_val = float(parts[2])
                        except:
                            max_val = subjects_config.get(name.lower().strip(), 100)
                    else:
                        max_val = subjects_config.get(name.lower().strip(), 100)
                    
                    if not max_val or max_val == 0:
                        max_val = 100
                    
                    total_obtained += marks_val
                    total_max += max_val
                    subject_marks.append({'name': name, 'marks': marks_val, 'max': max_val})
                    processed_fv_ids.add(fv.id)
                except ValueError:
                    pass
            except (IndexError):
                pass
        
        # Identify photo and signature
        elif (fv.field and fv.field.is_photo) or "photo" in label_lower or "passport" in label_lower:
            if not student_photo and fv.value != '-':
                student_photo = fv.value
            processed_fv_ids.add(fv.id)
        elif (fv.field and fv.field.is_signature) or "signature" in label_lower or "sign" in label_lower:
            if not student_signature and fv.value != '-':
                student_signature = fv.value
            processed_fv_ids.add(fv.id)

    # 3. Fetch ALL fields defined for this form to include non-filled ones
    from academics.models import FormField
    course_form = get_course_form(application.course)
    all_form_fields = FormField.objects.filter(form=course_form).select_related('section').order_by('section__order', 'order') if course_form else FormField.objects.none()
    
    # Map existing values to fields for easy lookup
    field_to_values = {}
    for fv in field_values:
        if fv.field_id not in field_to_values:
            field_to_values[fv.field_id] = []
        field_to_values[fv.field_id].append(fv)

    # Process all fields for structured display
    normal_fields = []
    added_fv_ids = set()
    for field in all_form_fields:
        values = field_to_values.get(field.id, [])
        
        if not values:
            # Create a mock fv for empty fields
            mock_fv = type('MockFV', (), {
                'field': field,
                'field_label': field.label,
                'value': '-',
                'display_value': '-',
                'id': None
            })
            values = [mock_fv]

        for fv in values:
            if fv.id:
                added_fv_ids.add(fv.id)
            if fv.id and fv.id in processed_fv_ids:
                continue

            # Skip internal subject-mark fields from normal listing
            label_lower = (fv.field.label if fv.field else fv.field_label or "").lower()
            if ":" in str(fv.value) and ("mark" in label_lower or "subject" in label_lower):
                continue

            # Standard processing for display_value
            if not hasattr(fv, 'display_value'):
                val = str(fv.value).strip()
                if fv.field and fv.field.field_type in ['select', 'radio'] and val != '-':
                    from academics.models import FieldOption
                    opt = FieldOption.objects.filter(field=fv.field, value=val).first()
                    fv.display_value = opt.display_text if opt else val
                else:
                    fv.display_value = val
            
            # Special case for exam name to show the friendly name
            if ("exam" in label_lower or "qualifying" in label_lower) and "marks" not in label_lower:
                if exam_obj:
                    fv.display_value = exam_obj.name
            
            # Robust ID-to-Name resolution for Full Name fallback
            if ("name" in label_lower or "candidate" in label_lower) and (not val or ":" in val or val == "None" or not val.strip() or val == "-"):
                if val == "-":
                    fv.display_value = application.student.first_name if application.student.first_name else application.student.username
                else:
                    fv.display_value = val
            
            normal_fields.append(fv)

    # Fallback: include any field_values not associated with form fields or already processed
    for fv in field_values:
        if fv.id and fv.id not in processed_fv_ids and fv.id not in added_fv_ids:
            label_lower = (fv.field.label if fv.field else fv.field_label or "").lower()
            if ":" in str(fv.value) and ("mark" in label_lower or "subject" in label_lower):
                continue
            val = str(fv.value or "").strip()
            if not hasattr(fv, 'display_value'):
                fv.display_value = val if val else '-'
            normal_fields.append(fv)

    percentage = (total_obtained / total_max * 100) if total_max > 0 else 0

    from applications.models import Payment
    payment = Payment.objects.filter(application=application).first()

    context = {
        'application': application,
        'app': application, 
        'field_values': normal_fields, 
        'subject_marks': subject_marks,
        'total_obtained': total_obtained,
        'total_max': total_max,
        'percentage': f"{percentage:.2f}",
        'photo': student_photo,
        'signature': student_signature,
        'payment': payment,
        'MEDIA_URL': settings.MEDIA_URL,
        'print_date': datetime.datetime.now().strftime('%d/%m/%Y %H:%M'),
    }

    return render(request, 'institute/view_application.html', context)



# # =========================
# def view_application(request, app_id):
#     application = get_object_or_404(Application, id=app_id)
#     institute = application.course.institute if application.course else None
    
#     # Efficiently fetch field values
#     field_values = application.field_values.select_related('field', 'field__section').order_by('field__section__order', 'field__order')
    
#     student_photo = None
#     student_signature = None
#     normal_fields = []
#     subject_marks = []
    
#     for fv in field_values:
#         label_lower = fv.field.label.lower()
        
#         # Check for photo and signature specifically using field flags or label keywords
#         if fv.field.is_photo or "photo" in label_lower or "passport" in label_lower:
#             student_photo = fv.value
#         if fv.field.is_signature or "signature" in label_lower:
#             student_signature = fv.value
            
#         # Subject marks handling: Support both "Subj:Marks" and "Subj:Marks:Max"
#         if fv.value and ":" in str(fv.value) and not fv.field.is_photo and not fv.field.is_signature:
#             parts = str(fv.value).split(":")
#             if len(parts) >= 2:
#                 subject_marks.append({
#                     'subject': parts[0].strip(),
#                     'marks': parts[1].strip(),
#                     'max': parts[2].strip() if len(parts) > 2 else "100"
#                 })
#         else:
#             normal_fields.append(fv)

#     return render(request, 'institute/view_application.html', {
#         'app': application,
#         'institute': institute,
#         'field_values': normal_fields, 
#         'subject_marks': subject_marks,
#         'photo': student_photo,
#         'signature': student_signature,
#         'MEDIA_URL': settings.get('MEDIA_URL', '/media/') if hasattr(settings, 'get') else getattr(settings, 'MEDIA_URL', '/media/'),
#         'print_date': datetime.datetime.now().strftime('%d/%m/%Y %H:%M')
#     })

# =========================
# RANKLIST 
# =========================

def calculate_total_and_percentage(application):
    total = 0
    max_total = 0
    qualified_total = 0
    main_subject_marks = 0
    sub_subject_marks = 0

    # Robust Exam Identification
    from academics.models import QualifyingExam
    exam_id = None
    for v in application.field_values.all():
        label = (v.field.label if v.field else v.field_label or "").lower()
        if ("exam" in label or "qualifying" in label) and "marks" not in label:
            val = str(v.value).strip()
            if val.isdigit():
                exam_id = int(val)
            elif val.lower().startswith('id:') and val[3:].strip().isdigit():
                exam_id = int(val[3:].strip())
            else:
                if v.field and v.field.field_type in ['select', 'radio']:
                    from academics.models import FieldOption
                    opt = FieldOption.objects.filter(field=v.field, value=val).first()
                    if opt:
                        val = opt.display_text
                
                ex_obj = QualifyingExam.objects.filter(name__iexact=val).first()
                if ex_obj:
                    exam_id = ex_obj.id
            if exam_id:
                break

    subjects_config = {}
    if exam_id:
        subjects = ExamSubject.objects.filter(exam_id=exam_id)
        for s in subjects:
            subjects_config[s.name.lower()] = {
                "include": s.include_in_rank,
                "main": s.is_main_subject,
                "sub": s.is_sub_subject,
                "max": s.max_marks,
                "pass": s.pass_mark
            }

    # calculate
    for fv in application.field_values.all():
        val_str = str(fv.value or "").strip()
        label_lower = (fv.field.label if fv.field else fv.field_label or "").lower()
        section_lower = (fv.field.section.name if fv.field and fv.field.section else fv.field_label or "").lower()
        is_qual_field = any(x in label_lower or x in section_lower for x in ["mark", "subject", "qualify", "exam"])
        if ":" in val_str and is_qual_field:
            try:
                parts = val_str.split(":")
                subject = parts[0].lower().strip()
                mark_val = float(parts[1].strip())
                
                # Dynamic Max Marks Lookup - PRIORITIZE STORED VALUE
                max_val = 100
                if len(parts) >= 3:
                    try:
                        max_val = float(parts[2])
                    except: pass
                
                if not max_val or max_val == 100:
                    config = subjects_config.get(subject, {"max": 100, "pass": 35, "include": False, "main": False, "sub": False})
                    if max_val == 100 or not max_val:
                        max_val = config.get("max", 100)
                else:
                    config = subjects_config.get(subject, {"max": 100, "pass": 35, "include": False, "main": False, "sub": False})
                
                if not max_val: max_val = 100
                
                if config.get("include", False):
                    total += mark_val
                    max_total += max_val
                    qualified_total += config.get("pass", 35)

                    if config.get("main"):
                        main_subject_marks = max(main_subject_marks, mark_val)
                    if config.get("sub"):
                        sub_subject_marks = max(sub_subject_marks, mark_val)

            except (ValueError, TypeError, IndexError):
                continue

    percentage = (total / max_total * 100) if max_total > 0 else 0
    return total, round(percentage, 2), main_subject_marks, sub_subject_marks, max_total, qualified_total

def rank_list_view(request):

    institute = get_current_institute(request)
    course_id = request.GET.get('course')
    year_id = request.GET.get('year')
    quota_id = request.GET.get('quota')

    # Show only Verified students (status='selected')
    from django.db import models
    applications = Application.objects.filter(
        institute=institute, 
        status='selected', 
        payment__status='success'
    ).select_related('course', 'student').prefetch_related(
        models.Prefetch(
            'field_values',
            queryset=ApplicationFieldValue.objects.select_related('field', 'field__section')
        )
    )

    if course_id:
        applications = applications.filter(course_id=course_id)

    if year_id:
        applications = applications.filter(academic_year_id=year_id)

    ranked_list = []
    available_quotas = set()

    for app in applications:
        total, percentage, main_mark, sub_mark, max_total, qualified_total = calculate_total_and_percentage(app)
        quota = get_student_quota(app)

        if quota and quota != "-":
            available_quotas.add(quota)

        if quota_id and quota.lower() != quota_id.lower():
            continue

        ranked_list.append({
            "app": app,
            "name": get_student_name(app),
            "course": app.course.name if app.course else "No Course",
            "quota": quota,
            "total": total,
            "max_total": max_total,
            "qualified_total": qualified_total,
            "percentage": percentage,
            "main_mark": main_mark,
            "sub_mark": sub_mark
        })

    #  SORT DESCENDING
    ranked_list.sort(
        key=lambda x: (x['percentage'], x['main_mark'], x['sub_mark']),
        reverse=True
    )

    #  ASSIGN RANK
    for i, item in enumerate(ranked_list, start=1):
        item['rank'] = i

    # Fetch additional distinct quotas from database for complete dropdown options
    distinct_db_quotas = ApplicationFieldValue.objects.filter(
        application__institute=institute,
        field_label__icontains='quota'
    ).exclude(
        value__in=[None, '', 'None', '-']
    ).exclude(
        field_type='file'
    ).exclude(
        field__field_type='file'
    ).exclude(
        value__icontains='.pdf'
    ).exclude(
        value__icontains='.jpg'
    ).exclude(
        field_label__icontains='document'
    ).exclude(
        field_label__icontains='proof'
    ).exclude(
        field_label__icontains='certificate'
    ).exclude(
        field_label__icontains='upload'
    ).values_list('value', flat=True).distinct()

    for q in distinct_db_quotas:
        if q and q.strip() and not any(ext in q.lower() for ext in ['.pdf', '.jpg', '.jpeg', '.png', '.doc', '.docx']):
            available_quotas.add(q.strip())

    quotas = sorted(list(available_quotas))

    context = {
        "ranked_list": ranked_list,
        "courses": Course.objects.filter(institute=institute),
        "years": AcademicYear.objects.filter(institute=institute, is_active=True),
        "quotas": quotas,
        "selected_quota": quota_id or "",
    }

    return render(request, "institute/rank_list.html", context)


# =========================
# EXPORT RANKLIST 
# =========================
def get_student_name(application):
    """
    Returns the student's name:
    Prioritizes application.display_name (dynamic application fields like Full Name,
    Applicant Name, Student Name) to avoid conflicts when a user account submits
    multiple applications or mobile number is shared, falling back to user first_name and username.
    """
    if not application:
        return ""
    if hasattr(application, 'display_name') and application.display_name:
        return application.display_name

    # 1. Check for field marked as is_name_field
    for v in application.field_values.all():
        if v.field and getattr(v.field, 'is_name_field', False) and v.value:
            return str(v.value).strip()
        
    # 2. Preferred candidate name labels
    preferred_labels = ['full name', 'applicant name', 'candidate name', 'student name', 'name of applicant', 'name of candidate']
    for v in application.field_values.all():
        field_label = (v.field.label if v.field else v.field_label) or ''
        fl_clean = field_label.lower().strip()
        if any(pref in fl_clean for pref in preferred_labels) and v.value and ":" not in str(v.value) and str(v.value).strip():
            return str(v.value).strip()

    # 3. Fallback to label search (excluding guardian/father/mother/board)
    excluded_words = ['father', 'mother', 'guardian', 'board', 'school', 'institution', 'college', 'place']
    for v in application.field_values.all():
        field_label = (v.field.label if v.field else v.field_label) or ''
        fl_clean = field_label.lower().strip()
        if "name" in fl_clean and not any(ex in fl_clean for ex in excluded_words):
            if v.value and ":" not in str(v.value) and str(v.value).strip():
                return str(v.value).strip()

    # 4. Check User model
    if application.student and application.student.first_name:
        return application.student.first_name.strip()

    if application.student:
        return application.student.username
    return f"Form #{application.id}"


def get_student_quota(application):
    """
    Extracts the quota value for an application, ignoring file uploads (e.g. death.pdf).
    """
    quota = "-"
    exact_quota_found = False

    for v in application.field_values.all():
        field_label = v.field.label if v.field else v.field_label
        if not field_label:
            continue

        lbl = field_label.lower().strip()
        val = str(v.value or "").strip()
        
        if not val or val in ["None", "-", ""]:
            continue

        if "admission quota" in lbl:
            quota = val
            exact_quota_found = True
            continue

        if "quota" in lbl and not exact_quota_found:
            # Skip document / upload field labels
            if any(word in lbl for word in ['document', 'proof', 'certificate', 'upload', 'file', 'pdf', 'image']):
                continue
                
            # Exclude file uploads
            is_file = False
            if hasattr(v, 'field_type') and v.field_type == 'file':
                is_file = True
            if v.field and hasattr(v.field, 'field_type') and v.field.field_type == 'file':
                is_file = True
            
            val_lower = val.lower()
            if any(ext in val_lower for ext in ['.pdf', '.jpg', '.jpeg', '.png', '.doc', '.docx']):
                is_file = True
                
            if not is_file:
                quota = val

    # Fallback to admission object if present
    if quota == "-" and hasattr(application, 'admission') and application.admission and getattr(application.admission, 'admission_quota', None):
        quota = application.admission.admission_quota

    return quota


@login_required
def export_rank_excel(request):
    institute = get_current_institute(request)
    if not institute:
        return HttpResponse("Unauthorized", status=401)
    course_id = request.GET.get('course')
    year_id = request.GET.get('year')
    quota_id = request.GET.get('quota')

    # Show only Verified students (status='selected')
    from django.db import models
    applications = Application.objects.filter(
        institute=institute, 
        status='selected', 
        payment__status='success'
    ).select_related('course', 'student').prefetch_related(
        models.Prefetch(
            'field_values',
            queryset=ApplicationFieldValue.objects.select_related('field', 'field__section')
        )
    )

    if course_id:
        applications = applications.filter(course_id=course_id)

    if year_id:
        applications = applications.filter(academic_year_id=year_id)

    ranked_list = []
    unique_subjects = []

    for app in applications:
        try:
            total, percentage, main_mark, sub_mark, max_total, qualified_total = calculate_total_and_percentage(app)
            
            # Extract student details and subjects
            mobile = "-"
            gender = "-"
            exam_name = "-"
            quota = get_student_quota(app)

            if quota_id and quota.lower() != quota_id.lower():
                continue

            choice1 = "-"
            choice2 = "-"
            choice3 = "-"
            subjects_data = {} # {name: {marks, max, pass}}
            
            # We need subjects_config for pass marks
            # First find exam_id
            exam_id = None
            for v in app.field_values.all():
                label = (v.field.label if v.field else v.field_label or "").lower()
                if ("exam" in label or "qualifying" in label) and "marks" not in label:
                    val = str(v.value).strip()
                    if val.isdigit(): exam_id = int(val)
                    elif val.lower().startswith('id:') and val[3:].strip().isdigit(): exam_id = int(val[3:].strip())
                    else:
                        from academics.models import QualifyingExam
                        ex_obj = QualifyingExam.objects.filter(name__iexact=val).first()
                        if ex_obj: exam_id = ex_obj.id
                    if exam_id: break

            subjects_config = {}
            if exam_id:
                from academics.models import ExamSubject
                for s in ExamSubject.objects.filter(exam_id=exam_id):
                    subjects_config[(s.name or "").lower().strip()] = {
                        "max": s.max_marks,
                        "pass": s.pass_mark,
                        "full_name": s.name
                    }

            for v in app.field_values.all():
                lbl = (v.field.label if v.field else v.field_label or "").lower()
                val = str(v.value or "").strip()
                
                if "mobile" in lbl or "phone" in lbl or "contact" in lbl:
                    mobile = val
                elif "gender" in lbl:
                    gender = val
                elif "choice 1" in lbl or "choice1" in lbl:
                    choice1 = val
                elif "choice 2" in lbl or "choice2" in lbl:
                    choice2 = val
                elif "choice 3" in lbl or "choice3" in lbl:
                    choice3 = val
                elif ("exam" in lbl or "qualifying" in lbl) and "marks" not in lbl:
                    if exam_id:
                        from academics.models import QualifyingExam
                        ex = QualifyingExam.objects.filter(id=exam_id).first()
                        exam_name = ex.name if ex else val
                    else:
                        exam_name = val
                
                if ":" in val:
                    section_lower = (v.field.section.name if v.field and v.field.section else v.field_label or "").lower()
                    is_qual_field = any(x in lbl or x in section_lower for x in ["mark", "subject", "qualify", "exam"])
                    if is_qual_field:
                        try:
                            parts = val.split(":")
                            if len(parts) >= 2:
                                s_name_raw = parts[0].strip()
                                s_marks = parts[1].strip()
                                
                                config = subjects_config.get(s_name_raw.lower(), {"max": 100, "pass": 35, "full_name": s_name_raw})
                                s_max = parts[2].strip() if len(parts) > 2 else str(config["max"])
                                s_pass = str(config["pass"])
                                
                                s_display_name = config["full_name"]
                                subjects_data[s_display_name] = {
                                    "marks": s_marks,
                                    "max": s_max,
                                    "pass": s_pass
                                }
                                if s_display_name not in unique_subjects:
                                    unique_subjects.append(s_display_name)
                        except: pass

            ranked_list.append({
                "name": get_student_name(app),
                "mobile": mobile,
                "gender": gender,
                "exam_name": exam_name,
                "subjects": subjects_data,
                "total": total,
                "max_total": max_total,
                "percentage": percentage,
                "main_mark": main_mark,
                "sub_mark": sub_mark,
                # Extra fields
                "date": app.created_at.strftime('%Y-%m-%d') if app.created_at else "-",
                "form_id": app.id,
                "quota": quota,
                "choice1": choice1,
                "choice2": choice2,
                "choice3": choice3
            })
        except Exception as e:
            import logging
            logger = logging.getLogger(__name__)
            logger.error(f"Error exporting application {app.id} to excel: {str(e)}", exc_info=True)
            continue

    # SORT DESCENDING
    ranked_list.sort(
        key=lambda x: (x['percentage'], x['main_mark'], x['sub_mark']),
        reverse=True
    )

    wb = Workbook()
    ws = wb.active
    ws.title = "Rank List"

    # HEADER
    header = ["Rank", "Name", "Mobile", "Gender", "Qualifying Examination"]
    # Subject Headers
    for sub in unique_subjects:
        header.extend([f"{sub} (Obtained)", f"{sub} (Out Of)", f"{sub} (Min Mark)"])
    header.extend(["Total Marks Obtained", "Maximum Marks Total", "Percentage", "Date", "Form No", "Student Name", "Mobile No.", "Quota", "Gender", "Choice1", "Choice2", "Choice3"])
    
    ws.append(header)

    # DATA
    for i, item in enumerate(ranked_list, start=1):
        row = [
            i,
            item['name'],
            item['mobile'],
            item['gender'],
            item['exam_name']
        ]
        for sub in unique_subjects:
            s_info = item['subjects'].get(sub, {"marks": "-", "max": "-", "pass": "-"})
            row.extend([s_info['marks'], s_info['max'], s_info['pass']])
            
        row.extend([
            item['total'],
            item['max_total'],
            f"{item['percentage']}%",
            item['date'],
            item['form_id'],
            item['name'],
            item['mobile'],
            item['quota'],
            item['gender'],
            item['choice1'],
            item['choice2'],
            item['choice3']
        ])
        ws.append(row)

    response = HttpResponse(
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    response['Content-Disposition'] = 'attachment; filename=rank_list.xlsx'

    from io import BytesIO
    output = BytesIO()
    wb.save(output)
    output.seek(0)
    response.content = output.read()

    return response

# =========================
# EXPORT STUDENT LIST
# =========================
@login_required
def excel_export_students(request):
    institute = get_current_institute(request)
    if not institute:
        return HttpResponse("Unauthorized", status=401)

    query = request.GET.get('q', '')
    course_filter = request.GET.get('course', '')
    year_filter = request.GET.get('year', '')
    status_filter = request.GET.get('status', '')

    admissions = Admission.objects.filter(application__institute=institute).select_related(
        'application', 'selected_course', 'application__academic_year', 'joining_period'
    ).prefetch_related(
        'application__field_values', 'application__field_values__field'
    ).order_by('-created_at')

    if query:
        admissions = admissions.filter(
            Q(register_number__icontains=query) |
            Q(application__id__icontains=query) |
            Q(application__field_values__value__icontains=query, application__field_values__field__is_name_field=True)
        ).distinct()

    if course_filter:
        admissions = admissions.filter(selected_course_id=course_filter)
    if year_filter:
        admissions = admissions.filter(application__academic_year_id=year_filter)
    if status_filter:
        admissions = admissions.filter(status=status_filter)

    wb = Workbook()
    ws = wb.active
    ws.title = "Student Inventory"

    headers = ["SL NO", "Register No", "Student Name", "Course", "Year/Period", "Admission Year", "Status"]
    ws.append(headers)

    for i, adm in enumerate(admissions, start=1):
        ws.append([
            i,
            adm.register_number,
            get_student_name(adm.application),
            adm.selected_course.name,
            adm.joining_period.name if adm.joining_period else "N/A",
            adm.application.academic_year.name if adm.application.academic_year else "N/A",
            adm.get_status_display()
        ])

    response = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response['Content-Disposition'] = f'attachment; filename=Students_Export_{datetime.datetime.now().strftime("%Y%m%d")}.xlsx'
    wb.save(response)
    return response

# =========================
# REGISTER
# =========================
def institute_register(request):
    if request.method == 'POST':

        username = request.POST.get('username')
        password = request.POST.get('password')
        institute_name = request.POST.get('institute_name')

        user = User.objects.create_user(
            username=username,
            password=password,
            role='institute'
        )

        institute = Institute.objects.create(
            user=user,
            name=institute_name,
            code=username.upper()
        )

        # link reverse
        user.institute = institute
        user.save()

        return redirect('/institute/login/')

    return render(request, 'institute/register.html')


# =========================
# OVERALL ADMINISTRATION DASHBOARD (PRIVILEGE-BASED)
# =========================
@login_required
def admin_overall_dashboard(request):
    """
    Overall Administration Dashboard per active institute.
    Privilege-based: Accessible only if perm_admin_dashboard is True or superuser.
    """
    if not (request.user.is_superuser or (hasattr(request.user, 'has_privilege') and request.user.has_privilege('perm_admin_dashboard'))):
        messages.error(request, "You do not have privilege to access the Administration Dashboard.")
        return redirect('/institute/dashboard/')

    institute = get_current_institute(request)
    if not institute:
        if request.user.is_staff or request.user.is_superuser:
            institute = Institute.objects.first()
        else:
            return redirect('/institute/register/')
    if not institute:
        return redirect('/')

    # Active Academic Year Filter
    active_year_param = request.GET.get('academic_year_id')
    academic_years = AcademicYear.objects.filter(institute=institute).order_by('-name')
    active_year = None
    if active_year_param == 'all':
        active_year = None
    elif active_year_param:
        active_year = academic_years.filter(id=clean_id_param(active_year_param)).first()
    else:
        # Default to the currently active academic year
        active_year = academic_years.filter(is_active=True).first() or academic_years.first()

    today = timezone.now().date()

    # 1. Student / Admissions Metrics (active students only for main counts)
    admissions_all = Admission.objects.filter(application__institute=institute)
    if active_year:
        admissions_all = admissions_all.filter(application__academic_year=active_year)

    admissions_base = admissions_all.filter(status='active')
    total_active_students = admissions_base.count()
    total_students_count = total_active_students
    total_warned_students = admissions_all.filter(status='warned').count()
    total_suspended_students = admissions_all.filter(status='suspended').count()

    apps_base = Application.objects.filter(institute=institute)
    if active_year:
        apps_base = apps_base.filter(academic_year=active_year)
    total_applications = apps_base.count()
    total_admitted_apps = apps_base.filter(status='admitted').count()
    total_pending_apps = apps_base.filter(status__in=['pending', 'pending_payment', 'submitted']).count()
    total_verified_apps = apps_base.filter(status__in=['selected', 'verified']).count()

    # 2. Academics & Courses
    active_courses = Course.objects.filter(institute=institute).order_by('name')
    total_courses_count = active_courses.count()
    total_classes_count = Class.objects.filter(course__institute=institute).count()

    # 3. Financial Collections
    from django.db.models import Sum, Q
    payments_base = StudentFeePayment.objects.filter(
        admission__application__institute=institute,
        is_cancelled=False
    )
    if active_year:
        payments_base = payments_base.filter(admission__application__academic_year=active_year)

    paid_admission_ids = set(payments_base.values_list('admission_id', flat=True))
    paid_students_count = admissions_base.filter(id__in=paid_admission_ids).count()
    pending_students_count = max(0, total_students_count - paid_students_count)
    paid_students_pct = round((paid_students_count / total_students_count * 100), 1) if total_students_count > 0 else 0.0
    pending_students_pct = round(100.0 - paid_students_pct, 1) if total_students_count > 0 else 0.0

    # Today's Collections
    today_payments = payments_base.filter(payment_date=today)
    today_fee = today_payments.aggregate(total=Sum('amount_paid'))['total'] or 0.0
    today_fine = today_payments.aggregate(total=Sum('fine_paid'))['total'] or 0.0
    today_collection_total = float(today_fee) + float(today_fine)
    today_transactions_count = today_payments.values('receipt_number').distinct().count()

    # Total Overall Collected
    total_fee_collected = payments_base.aggregate(total=Sum('amount_paid'))['total'] or 0.0
    total_fine_collected = payments_base.aggregate(total=Sum('fine_paid'))['total'] or 0.0
    total_collection_grand = float(total_fee_collected) + float(total_fine_collected)

    # Total Discounts Granted
    total_discounts_granted = admissions_base.aggregate(total=Sum('discount_amount'))['total'] or 0.0

    # Total Outstanding Dues across active students
    total_outstanding_dues = 0.0
    total_overdue_dues = 0.0
    for adm in admissions_base.filter(status='active').select_related(
        'assigned_class', 'assigned_class_year', 'assigned_fee_category', 'selected_course', 'application__academic_year'
    ):
        active_cls = adm.assigned_class or (adm.assigned_class_year.class_obj if adm.assigned_class_year else None)
        if active_cls and adm.assigned_class_year and adm.assigned_fee_category and adm.application:
            fs = FeeStructure.objects.filter(
                academic_year=adm.application.academic_year,
                institute=institute,
                course=adm.selected_course,
                class_obj=active_cls,
                class_year=adm.assigned_class_year,
                fee_category=adm.assigned_fee_category
            ).first()
            if fs:
                for head in fs.heads.filter(is_active=True):
                    discount_pct = adm.custom_discount_percentage if adm.custom_discount_percentage is not None else (adm.assigned_fee_category.discount_percentage if adm.assigned_fee_category else 0)
                    disc_amount = float(head.amount) * (1 - float(discount_pct or 0) / 100)
                    
                    payments = StudentFeePayment.objects.filter(admission=adm, fee_head=head, is_cancelled=False)
                    paid = sum(float(p.amount_paid) for p in payments)
                    
                    # Deduct manual discounts / concessions recorded for this head or student
                    head_man_disc = 0.0
                    for p in payments:
                        if p.remarks and '[Discount: ' in p.remarks:
                            try:
                                head_man_disc += float(p.remarks.split('[Discount: ')[1].split(']')[0])
                            except Exception:
                                pass
                    if head_man_disc == 0 and float(adm.discount_amount or 0) > 0:
                        head_man_disc = float(adm.discount_amount or 0)
                        
                    effective_head_demand = max(0.0, disc_amount - head_man_disc)
                    pending = max(0.0, effective_head_demand - paid)
                    
                    total_outstanding_dues += pending
                    if pending > 0 and head.due_date and head.due_date < today:
                        total_overdue_dues += pending

    total_expected_fees = total_collection_grand + total_outstanding_dues
    fee_paid_pct = round((total_collection_grand / total_expected_fees * 100), 1) if total_expected_fees > 0 else (100.0 if total_collection_grand > 0 else 0.0)
    fee_pending_pct = round(100.0 - fee_paid_pct, 1) if total_expected_fees > 0 else 0.0
    fee_circle_offset = round(282.74 * (1.0 - (fee_paid_pct / 100.0)), 2)

    # 4. Recent Collections Feed (latest receipts)
    recent_payments_qs = StudentFeePayment.objects.filter(
        admission__application__institute=institute
    ).select_related(
        'admission', 'admission__application', 'admission__application__student',
        'admission__selected_course', 'admission__assigned_class', 'fee_head__fee_type'
    ).order_by('-created_at', '-id')[:30]
    recent_receipts = group_payments_by_receipt(recent_payments_qs)[:8]

    # 5. Recent Admissions (latest 6 students)
    recent_admissions = admissions_base.select_related(
        'application', 'application__student', 'selected_course', 'assigned_class', 'assigned_class_year'
    ).order_by('-created_at')[:6]

    # 6. Course-wise Breakdown
    course_stats = []
    for c in active_courses[:6]:
        c_students = admissions_base.filter(selected_course=c).count()
        c_paid = payments_base.filter(admission__selected_course=c).aggregate(t=Sum('amount_paid'))['t'] or 0.0
        c_pct = round(c_students / total_students_count * 100, 1) if total_students_count > 0 else 0.0
        course_stats.append({
            'course': c,
            'name': c.name,
            'student_count': c_students,
            'pct': c_pct,
            'total_paid': float(c_paid)
        })

    # 7. Monthly Intake / Admissions 6-month Bar Chart Trend
    import calendar
    months_trend = []
    curr_date = today.replace(day=1)
    for i in range(5, -1, -1):
        m_year = curr_date.year
        m_month = curr_date.month - i
        while m_month <= 0:
            m_month += 12
            m_year -= 1
        _, last_day = calendar.monthrange(m_year, m_month)
        m_start = datetime.date(m_year, m_month, 1)
        m_end = datetime.date(m_year, m_month, last_day)
        m_name = m_start.strftime('%b')
        m_count = admissions_base.filter(created_at__date__gte=m_start, created_at__date__lte=m_end).count()
        if m_count == 0:
            m_count = apps_base.filter(created_at__date__gte=m_start, created_at__date__lte=m_end).count()
        months_trend.append({'month': m_name, 'count': m_count})

    max_m_cnt = max([m['count'] for m in months_trend] + [1])
    for m in months_trend:
        m['height_pct'] = max(18, int((m['count'] / max_m_cnt) * 100)) if m['count'] > 0 else 10

    # 8. Staff Count, Notices & Quick Info
    staff_count = User.objects.filter(Q(institute=institute) | Q(accessible_institutes=institute)).distinct().count()
    top_class = Class.objects.filter(course__institute=institute).first()
    top_class_name = top_class.name if top_class else "1 SEM-test"
    top_dept_name = active_courses.first().name if active_courses.exists() else "Computer Science"
    notices = NoticeBoard.objects.filter(institute=institute).order_by('-created_at')[:4]

    # 9. Upcoming Events & Calendar
    from academics.models import AcademicEvent
    upcoming_events = AcademicEvent.objects.filter(
        institute=institute,
        start_date__gte=today
    ).order_by('start_date', 'id')[:5]

    # 10. Unified Chronological Activity Feed
    recent_activities = []
    for r in recent_receipts[:4]:
        st_name = r['admission'].application.display_name if (r.get('admission') and r['admission'].application) else 'Student'
        recent_activities.append({
            'title': f"Fee Paid: {st_name} (₹{r['grand_total']:.0f})",
            'subtitle': f"Receipt #{r['receipt_number']} • {r.get('payment_mode_display', 'Fee')}",
            'time': r.get('created_at') or r.get('payment_date'),
            'type': 'payment'
        })
    for adm in recent_admissions[:3]:
        st_name = adm.application.display_name if adm.application else 'Candidate'
        c_name = adm.selected_course.name if adm.selected_course else 'Program'
        recent_activities.append({
            'title': f"New Admission: {st_name}",
            'subtitle': f"{c_name} • Reg: {adm.register_number}",
            'time': adm.created_at,
            'type': 'admission'
        })
    for n in notices[:2]:
        recent_activities.append({
            'title': f"Notice: {n.title}",
            'subtitle': "Published to institute board",
            'time': n.created_at,
            'type': 'notice'
        })
    recent_activities.sort(key=lambda x: str(x['time'] or ''), reverse=True)
    recent_activities = recent_activities[:5]

    return render(request, 'institute/admin_overall_dashboard.html', {
        'institute': institute,
        'academic_years': academic_years,
        'active_year': active_year,
        'today': today,
        'total_students_count': total_students_count,
        'total_active_students': total_active_students,
        'total_warned_students': total_warned_students,
        'total_suspended_students': total_suspended_students,
        'paid_students_count': paid_students_count,
        'pending_students_count': pending_students_count,
        'paid_students_pct': paid_students_pct,
        'pending_students_pct': pending_students_pct,
        'total_applications': total_applications,
        'total_admitted_apps': total_admitted_apps,
        'total_pending_apps': total_pending_apps,
        'total_verified_apps': total_verified_apps,
        'total_courses_count': total_courses_count,
        'total_classes_count': total_classes_count,
        'today_collection_total': today_collection_total,
        'today_transactions_count': today_transactions_count,
        'total_collection_grand': total_collection_grand,
        'total_discounts_granted': float(total_discounts_granted),
        'total_outstanding_dues': total_outstanding_dues,
        'total_overdue_dues': total_overdue_dues,
        'total_expected_fees': total_expected_fees,
        'fee_paid_pct': fee_paid_pct,
        'fee_pending_pct': fee_pending_pct,
        'fee_circle_offset': fee_circle_offset,
        'months_trend': months_trend,
        'staff_count': staff_count,
        'top_class_name': top_class_name,
        'top_dept_name': top_dept_name,
        'notices': notices,
        'upcoming_events': upcoming_events,
        'recent_activities': recent_activities,
        'recent_receipts': recent_receipts,
        'recent_admissions': recent_admissions,
        'course_stats': course_stats,
    })


# =========================
# DASHBOARD
# =========================
@login_required
def institute_dashboard(request):
    institute = get_current_institute(request)
    if not institute:
        if request.user.is_staff or request.user.is_superuser:
            institute = Institute.objects.first()
        else:
            return redirect('/institute/register/')
    if not institute:
        return redirect('/')

    # Support filtering and search
    query = request.GET.get('q', '')
    course_filter = request.GET.get('course', '')
    year_filter = request.GET.get('year', '')
    status_filter = request.GET.get('status', '')
    date_from = request.GET.get('date_from', '')
    date_to = request.GET.get('date_to', '')
    fee_category_filter = request.GET.get('fee_category', '')
    quota_filter = request.GET.get('quota', '')

    # REQUIREMENT: Only students with Payment Status = Paid should appear
    apps = Application.objects.filter(
        institute=institute, 
        payment__status='success'
    ).select_related(
        'course', 'academic_year', 'admission'
    ).prefetch_related(
        'field_values', 'field_values__field'
    ).order_by('-created_at')

    if query:
        apps = apps.filter(
            Q(id__icontains=query) |
            Q(admission__register_number__icontains=query) |
            Q(field_values__value__icontains=query, field_values__field__is_name_field=True)
        ).distinct()

    if course_filter:
        apps = apps.filter(course_id=course_filter)
    if year_filter:
        apps = apps.filter(academic_year_id=year_filter)
    
    # Status filter is combined (Application status vs Admission status)
    if status_filter:
        if status_filter in ['active', 'warned', 'suspended', 'trashed']:
            apps = apps.filter(admission__status=status_filter)
        elif status_filter in ['submitted', 'pending', 'selected', 'rejected', 'hold']:
            apps = apps.filter(status=status_filter)
        else:
            # Try both if unknown
            apps = apps.filter(Q(status=status_filter) | Q(admission__status=status_filter))

    if date_from:
        apps = apps.filter(created_at__date__gte=date_from)
    if date_to:
        apps = apps.filter(created_at__date__lte=date_to)
    if fee_category_filter:
        apps = apps.filter(selected_fee_type__name=fee_category_filter)
    if quota_filter:
        apps = apps.filter(
            field_values__field_label__icontains='quota',
            field_values__value=quota_filter
        )

    # Performance: Pagination
    paginator = Paginator(apps, 50)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    # Process names and fields for display
    processed_admissions = []
    for app in page_obj:
        name = get_student_name(app)
        
        # Extract Contact, Caste, Gender, etc.
        contact = "-"
        gender = "-"
        quota = "-"
        remarks = app.remarks or ""
        
        exact_quota_found = False

        # Optimized field extraction
        for v in app.field_values.all():
            field_label = v.field.label if v.field else v.field_label
            if not field_label:
                continue

            lbl = field_label.lower().strip()
            val = v.value
            
            if not val or str(val).strip() == "None": continue

            if "admission quota" in lbl:
                quota = str(val).strip()
                exact_quota_found = True
                continue

            if "phone" in lbl or "mobile" in lbl or "contact" in lbl:
                contact = val
            elif "gender" in lbl:
                gender = val
            elif "quota" in lbl and not exact_quota_found:
                # Explicitly skip if the label asks for a document, proof, etc.
                if any(word in lbl for word in ['document', 'proof', 'certificate', 'upload', 'file', 'pdf', 'image']):
                    continue
                    
                # Exclude file uploads from being captured as the 'quota' string
                is_file = False
                if hasattr(v, 'field_type') and v.field_type == 'file':
                    is_file = True
                if v.field and hasattr(v.field, 'field_type') and v.field.field_type == 'file':
                    is_file = True
                
                val_lower = str(val).strip().lower()
                if any(ext in val_lower for ext in ['.pdf', '.jpg', '.jpeg', '.png', '.doc']):
                    is_file = True
                    
                if not is_file:
                    quota = val
            elif "remarks" in lbl or "comment" in lbl:
                if not remarks:
                    remarks = val

        processed_admissions.append({
            'form_id': app.id,
            'student_name': name,
            'contact': contact,
            'gender': gender,
            'quota': quota,
            'fee_category': app.selected_fee_type.name if app.selected_fee_type else "-",
            'remarks': remarks,
            'status': app.status,
            'status_display': app.get_status_display(),
        })

    courses = Course.objects.filter(institute=institute)
    years = AcademicYear.objects.filter(institute=institute, is_active=True)
    
    from academics.models import ApplicationFeeType
    fee_categories = ApplicationFeeType.objects.filter(form__course__institute=institute, is_active=True).values_list('name', flat=True).distinct()
    if not fee_categories:
        fee_categories = ApplicationFeeType.objects.filter(is_active=True).values_list('name', flat=True).distinct()

    # Get distinct quotas for filter dropdown
    distinct_quotas = ApplicationFieldValue.objects.filter(
        application__institute=institute,
        field_label__icontains='quota'
    ).exclude(
        value__in=[None, '', 'None', '-']
    ).exclude(
        field_type='file'
    ).exclude(
        field__field_type='file'
    ).exclude(
        value__icontains='.pdf'
    ).exclude(
        value__icontains='.jpg'
    ).values_list('value', flat=True).distinct()
    quotas = sorted(list(set(q.strip() for q in distinct_quotas if q and q.strip())))

    # REQUIREMENT: Notice Board visibility for all users
    from academics.models import NoticeBoard
    notices = NoticeBoard.objects.filter(
        is_active=True,
        course__isnull=True,
        assigned_class__isnull=True
    ).order_by('-created_at')[:10]

    return render(request, 'institute/dashboard.html', {
        'page_obj': page_obj,
        'admissions': processed_admissions,
        'courses': courses,
        'years': years,
        'fee_categories': fee_categories,
        'quotas': quotas,
        'selected_course': course_filter,
        'selected_year': year_filter,
        'selected_status': status_filter,
        'selected_fee_category': fee_category_filter,
        'selected_quota': quota_filter,
        'date_from': date_from,
        'date_to': date_to,
        'query': query,
        'notices': notices
    })

# =========================
# STD NAME EXTRACT
# =========================
# Name extraction handled by the global helper function at line 842.




# =========================
# EDIT APPLICATION
# =========================
@login_required
def edit_application(request, app_id):

    app = get_object_or_404(Application, id=app_id)

    # =========================
    # GET FORM FIELDS
    # =========================
    fields = []
    course_form = get_course_form(app.course)
    if course_form:
        fields = FormField.objects.filter(
            form=course_form
        ).select_related('section').order_by('section__order', 'order')

    # ATTACH VALUES TO FIELDS
    # Use order_by('id') so that if duplicates exist, the latest one (highest ID) is kept in the dictionary
    # CRITICAL: Exclude snapshot values (containing :) from field_values used for form rendering
    field_values_by_id = {}
    field_values_by_label = {}
    for v in app.field_values.all().order_by('id'):
        val_str = str(v.value or "")
        if ":" not in val_str: 
            if v.field_id:
                field_values_by_id[v.field_id] = v.value
            lbl = (v.field.label if v.field else v.field_label or "").lower().replace('*', '').strip()
            if lbl:
                field_values_by_label[lbl] = v.value

    adm = getattr(app, 'admission', None) or Admission.objects.filter(application=app).first()
    is_collection_locked = bool(
        adm and not request.user.is_superuser and student_has_active_collections(adm)
    )

    for f in fields:
        val = field_values_by_id.get(f.id, "")
        clean_lbl = f.label.lower().replace('*', '').strip()

        if not val or ":" in str(val):
            val = field_values_by_label.get(clean_lbl, "")

        if not val or str(val).lower() in ['none', 'null', 'select', '', '-', 'empty']:
            if any(x in clean_lbl for x in ["guardian mobile", "father mobile", "mother mobile", "parent mobile", "guardian phone", "father phone", "mother phone", "parent phone", "guardian contact", "emergency contact"]):
                val = adm.guardian_mobile if adm else ""
            elif any(x in clean_lbl for x in ["guardian name", "father name", "mother name", "parent name"]):
                val = adm.guardian_name if adm else ""
            elif "care of" in clean_lbl:
                val = adm.care_of if adm else ""
            elif any(x in clean_lbl for x in ["full name", "candidate name", "student name", "first name"]) or clean_lbl == "name":
                val = app.student.first_name if app.student and app.student.first_name else (app.student.username if app.student else "")
            elif any(x in clean_lbl for x in ["mobile", "phone", "contact"]):
                val = app.student.username if app.student and app.student.username else (app.student.mobile_number if app.student else "")
                if not val and adm:
                    val = adm.guardian_mobile
            elif "email" in clean_lbl:
                val = app.student.email if app.student and app.student.email else ""
            elif any(x in clean_lbl for x in ["registration", "reg id", "reg_id", "admission no"]):
                val = adm.registration_id if adm else ""
            elif any(x in clean_lbl for x in ["date of join", "joining date", "doj"]):
                val = str(adm.date_of_join) if (adm and adm.date_of_join) else ""
            elif any(x in clean_lbl for x in ["admission quota", "quota"]):
                val = adm.admission_quota if adm else ""
            elif "relationship" in clean_lbl:
                val = adm.relationship if adm else ""
            elif "address" in clean_lbl:
                val = adm.guardian_address if adm else ""

        # Resolve Field Options for non-choice fields (e.g. text fields used as ID holders)
        if f.field_type not in ['select', 'radio', 'checkbox'] and val:
            from academics.models import FieldOption
            opt = FieldOption.objects.filter(field=f, value=val).first()
            if opt:
                val = opt.display_text

        if not val or str(val).lower() in ['none', 'null', 'select', '', '-', 'empty']:
            val = ""

        f.current_value = val
        f.value = val  # Support templates using .value or .current_value
        f.is_locked = bool(is_collection_locked and _is_locked_profile_field_label(f.label))

    # =========================
    # SAVE (POST)
    # =========================
    if request.method == 'POST':

        for field in fields:
            if is_collection_locked and _is_locked_profile_field_label(field.label):
                continue
            key = f'field_{field.id}'
            clean_lbl = field.label.lower().replace('*', '').strip()
            
            # FILE FIELD
            if field.field_type == 'file':
                file_obj = request.FILES.get(key)

                if file_obj:
                    # Clean up duplicates to avoid MultipleObjectsReturned
                    ApplicationFieldValue.objects.filter(application=app, field=field).delete()
                    ApplicationFieldValue.objects.filter(application=app, field_label__iexact=field.label).delete()
                    from django.core.files.storage import FileSystemStorage
                    fs = FileSystemStorage()
                    filename = fs.save(file_obj.name, file_obj)
                    ApplicationFieldValue.objects.create(
                        application=app,
                        field=field,
                        field_label=field.label,
                        field_type=field.field_type,
                        value=filename
                    )

            else:
                val = request.POST.get(key)

                if val is not None:
                    # Clean up duplicates to avoid MultipleObjectsReturned
                    # and ensure we only have one record per field
                    fvs = ApplicationFieldValue.objects.filter(Q(application=app, field=field) | Q(application=app, field_label__iexact=field.label))
                    if fvs.count() > 1:
                        fvs.delete()
                        ApplicationFieldValue.objects.create(
                            application=app,
                            field=field,
                            field_label=field.label,
                            field_type=field.field_type,
                            value=val
                        )
                    else:
                        ApplicationFieldValue.objects.update_or_create(
                            application=app,
                            field=field,
                            defaults={
                                'value': val,
                                'field_label': field.label,
                                'field_type': field.field_type
                            }
                        )

                    # SYNC BASIC DETAILS BACK TO USER AND ADMISSION MODELS
                    if any(x in clean_lbl for x in ["guardian mobile", "father mobile", "mother mobile", "parent mobile", "guardian phone", "father phone", "mother phone", "parent phone", "guardian contact", "emergency contact"]) and val:
                        if adm:
                            adm.guardian_mobile = val
                            adm.save()
                    elif any(x in clean_lbl for x in ["guardian name", "father name", "mother name", "parent name"]) and val:
                        if adm:
                            adm.guardian_name = val
                            adm.save()
                    elif "care of" in clean_lbl and val:
                        if adm:
                            adm.care_of = val
                            adm.save()
                    elif (any(x in clean_lbl for x in ["full name", "candidate name", "student name", "first name"]) or clean_lbl == "name") and val:
                        if app.student:
                            app.student.first_name = val
                            try:
                                app.student.save()
                            except Exception:
                                pass
                    elif any(x in clean_lbl for x in ["mobile", "phone", "contact"]) and val:
                        if app.student:
                            from accounts.models import User
                            user_with_mobile = User.objects.filter(mobile_number=val).exclude(id=app.student.id).exists()
                            user_with_username = User.objects.filter(username=val).exclude(id=app.student.id).exists()
                            
                            try:
                                if not user_with_username:
                                    app.student.username = val
                                if not user_with_mobile:
                                    app.student.mobile_number = val
                                app.student.save()
                            except Exception:
                                pass
                    elif "email" in clean_lbl and val:
                        if app.student:
                            app.student.email = val
                            try:
                                app.student.save()
                            except Exception:
                                pass
                    elif any(x in clean_lbl for x in ["registration", "reg id", "reg_id", "admission no"]) and val:
                        if adm:
                            adm.registration_id = val
                            adm.save()
                    elif any(x in clean_lbl for x in ["date of join", "joining date", "doj"]) and val:
                        if adm:
                            try:
                                adm.date_of_join = datetime.datetime.strptime(val, '%Y-%m-%d').date()
                                adm.save()
                            except Exception:
                                pass
                    elif any(x in clean_lbl for x in ["admission quota", "quota"]) and val:
                        if adm:
                            adm.admission_quota = val
                            adm.save()
                    elif "relationship" in clean_lbl and val:
                        if adm:
                            adm.relationship = val
                            adm.save()
                    elif "address" in clean_lbl and val:
                        if adm:
                            adm.guardian_address = val
                            adm.save()

        # =========================
        #  UPDATE SUBJECTS (FIXED)
        # =========================
        # =========================
        #  UPDATE SUBJECTS (Parsing correctly)
        # =========================
        # Delete only "marks" type values to replace them
        ApplicationFieldValue.objects.filter(
            application=app,
            value__contains=":"
        ).exclude(
            field__field_type='file' # Don't delete file values which might have colons (rare but possible)
        ).delete()

        # Only target fields in the 'Qualifying Examination' section or similar
        qe_field = None
        if course_form:
            qe_field = FormField.objects.filter(form=course_form, section__name__icontains="Qualifi").first()
            if not qe_field:
                qe_field = FormField.objects.filter(form=course_form, label__icontains="Qualifi").first()
            if not qe_field:
                qe_field = FormField.objects.filter(form=course_form, section__name__icontains="mark").first()

        for key in request.POST:
            if key.startswith("subject_"):
                subject_name = key.replace("subject_", "").strip()
                marks = request.POST.get(key)
                max_val = request.POST.get(f"max_{subject_name}", "100")
                if marks is not None and marks != "": # Save even if 0
                    ApplicationFieldValue.objects.create(
                        application=app,
                        field=qe_field,
                        field_label=qe_field.label if qe_field else "Qualifying Examination Marks",
                        field_type="text", # Snapshot fields
                        value=f"{subject_name}:{marks}:{max_val}"
                    )

        # =========================
        # STATUS + REMARKS
        # =========================
        old_status = app.status
        app.status = request.POST.get('status')
        app.remarks = request.POST.get('remarks')
        app.save()

        # Trigger Email if status changed
        if old_status != app.status:
            send_status_email(app, app.status)

        return redirect('/institute/dashboard/')

    # 1. Identify Qualifying Exam and Subjects Configuration
    exam_id = None
    exam_obj = None
    subjects_config = {}

    # Identify the examination from form values
    for fv in app.field_values.all().order_by('-id'): # Check latest first
        label = (fv.field.label if fv.field else fv.field_label or "").lower()
        val = str(fv.value).strip()
        
        # Skip snapshots when looking for the Exam ID
        if ":" in val: continue

        if ("exam" in label or "qualifying" in label) and "marks" not in label:
            # If it's a choice/code, resolve the display name first
            if fv.field and fv.field.field_type in ['select', 'radio']:
                from academics.models import FieldOption
                opt = FieldOption.objects.filter(field=fv.field, value=val).first()
                if opt:
                    val = opt.display_text

            if val.isdigit():
                exam_id = int(val)
            else:
                from academics.models import QualifyingExam
                ex = QualifyingExam.objects.filter(name__iexact=val).first()
                if ex: 
                    exam_id = ex.id
                    exam_obj = ex
            if exam_id: break

    if exam_id and not exam_obj:
        from academics.models import QualifyingExam
        exam_obj = QualifyingExam.objects.filter(id=exam_id).first()

    if exam_obj:
        from academics.models import ExamSubject
        for s in ExamSubject.objects.filter(exam=exam_obj):
            subjects_config[s.name.lower().strip()] = {
                "max": s.max_marks,
                "pass": s.pass_mark,
                "name": s.name
            }

    # 2. Extract ALL stored marks (exact copy requirement)
    # We use a dictionary to keep the latest value for each subject name
    stored_marks = {}
    for v in app.field_values.all():
        val_str = str(v.value or "").strip()
        # Same logic as view_application: check for colon and numeric second part
        label_lower = (v.field.label if v.field else v.field_label or "").lower()
        section_lower = (v.field.section.name if v.field and v.field.section else v.field_label or "").lower()
        is_qual_field = any(x in label_lower or x in section_lower for x in ["mark", "subject", "qualify", "exam"])
        if ":" in val_str and is_qual_field:
            label_lower = (v.field.label if v.field else v.field_label or "").lower()
            is_media = any(x in label_lower for x in ["photo", "signature", "sign"])
            if is_media: continue

            parts = val_str.split(":")
            if len(parts) >= 2:
                s_name = parts[0].strip()
                s_marks = parts[1].strip()
                s_max = parts[2].strip() if len(parts) >= 3 else None
                
                # Check if second part is numeric to avoid false positives
                try:
                    float(s_marks)
                    stored_marks[s_name.lower().strip()] = {
                        "name": s_name,
                        "marks": s_marks,
                        "max": s_max
                    }
                except ValueError:
                    continue

    # 3. Prepare final subjects list
    subjects = []
    processed_names = set()

    # Priority 1: Subjects from Exam Configuration (maintains order)
    if exam_obj:
        from academics.models import ExamSubject
        for es in ExamSubject.objects.filter(exam=exam_obj).order_by('id'):
            es_name_lower = es.name.lower().strip()
            val = stored_marks.get(es_name_lower)
            
            marks = val["marks"] if val else ""
            # Prioritize stored max marks, fallback to config
            max_val = val["max"] if val and val["max"] else es.max_marks
            
            subjects.append({
                "name": es.name,
                "marks": marks,
                "max": max_val,
                "pass": es.pass_mark
            })
            processed_names.add(es_name_lower)

    # Priority 2: Any other marks found in DB but not in config (the "exact copy" part)
    for name_lower, data in stored_marks.items():
        if name_lower not in processed_names:
            config = subjects_config.get(name_lower, {"max": 100, "pass": 35})
            subjects.append({
                "name": data["name"],
                "marks": data["marks"],
                "max": data["max"] or config["max"],
                "pass": config["pass"]
            })
        
        

    # =========================
    # RENDER
    # =========================
    return render(request, 'institute/edit_application.html', {
        'app': app,
        'fields': fields,
        'subjects': subjects,
        'is_collection_locked': is_collection_locked,
    })

# Note: update_student_status is defined below under Student List section


# ✅ EXCEL TEMPLATE DOWNLOAD
@login_required
def download_excel_template(request):
    wb = Workbook()
    ws = wb.active
    ws.title = "Student Import Template"
    
    headers = [
        "Full Name *", "Mobile Number *", "Email Address *", "Gender *",
        "Date of birth *", "Religion *", "Aadhaar No. *", "Registration ID *", 
        "Date of Join *", "Admission Quota *", "Academic Session *", "Select Course *",
        "Fee Category", "Assign Student to Class", "Assign Student to Class Year / Semester",
        "Joining Period (Excludes Previous Fees)",
        "Care Of", "Guardian Name", "Guardian Mobile", "Relationship", "Guardian Address"
    ]
    
    # Add dynamic form fields as extra columns if available
    dynamic_fields = FormField.objects.filter(form__course__institute=get_current_institute(request)).values_list('label', flat=True).distinct()
    for field_label in dynamic_fields:
        if field_label not in headers:
            headers.append(f"Field: {field_label}")

    ws.append(headers)
    
    # Add sample row matching requested fields
    sample_row = [
        "ABC", "9856565656", "abc@gmail.com", "Male",
        "2000-01-15", "Islam", "123456789012", "123",
        "01-06-2026", "Management", "2026-27", "Bachelor of Pharmacy",
        "GENERAL", "B.Pharm", "1 SEMESTER", "1st Year",
        "", "", "", "", ""
    ]
    ws.append(sample_row)

    # Adjust column widths
    for i, _ in enumerate(headers, 1):
        ws.column_dimensions[get_column_letter(i)].width = 25

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = 'attachment; filename="student_import_template.xlsx"'
    wb.save(response)
    return response


# ✅ EXCEL BULK IMPORT
@login_required
def excel_import_students(request):
    if request.method == 'POST':
        excel_file = request.FILES.get('excel_file')
        if not excel_file:
            return JsonResponse({'status': 'error', 'message': 'No file uploaded'}, status=400)

        try:
            wb = load_workbook(excel_file, data_only=True)
            ws = wb.active
            
            rows = list(ws.iter_rows(values_only=True))
            if not rows or len(rows) < 2:
                return JsonResponse({'status': 'error', 'message': 'The Excel file contains no data rows.'}, status=400)

            raw_headers = rows[0]
            header_map = {}
            field_cols = {}

            for idx, h in enumerate(raw_headers):
                if not h:
                    continue
                h_str = str(h).strip()
                h_clean = h_str.lower().replace('*', '').replace('(', '').replace(')', '').strip()
                
                if h_str.startswith("Field: "):
                    field_cols[h_str.replace("Field: ", "").strip()] = idx
                elif 'full name' in h_clean or 'student name' in h_clean:
                    header_map['full_name'] = idx
                elif 'mobile' in h_clean or 'phone' in h_clean:
                    header_map['mobile'] = idx
                elif 'email' in h_clean:
                    header_map['email'] = idx
                elif 'gender' in h_clean:
                    header_map['gender'] = idx
                elif 'date of birth' in h_clean or 'dob' in h_clean or 'birth' in h_clean:
                    header_map['date_of_birth'] = idx
                elif 'religion' in h_clean:
                    header_map['religion'] = idx
                elif 'aadhaar' in h_clean or 'aadhar' in h_clean:
                    header_map['aadhaar_no'] = idx
                elif 'registration' in h_clean or 'reg id' in h_clean or 'reg_id' in h_clean or 'adm no' in h_clean or 'admission no' in h_clean:
                    header_map['registration_id'] = idx
                elif 'joining period' in h_clean or ('period' in h_clean and 'date' not in h_clean):
                    header_map['joining_period'] = idx
                elif any(k in h_clean for k in ['date of join', 'joining date', 'admission date', 'date of admission', 'doj', 'admitted date', 'date of adm']) or ('join' in h_clean and 'period' not in h_clean):
                    header_map['date_of_join'] = idx
                elif 'quota' in h_clean:
                    header_map['admission_quota'] = idx
                elif 'academic session' in h_clean or 'academic year' in h_clean or 'session' in h_clean or 'batch' in h_clean:
                    header_map['academic_session'] = idx
                elif 'select course' in h_clean or 'course' in h_clean:
                    header_map['course'] = idx
                elif 'fee category' in h_clean:
                    header_map['fee_category'] = idx
                elif any(k in h_clean for k in ['class year', 'semester', 'sem', 'sub category', 'level']) or h_clean == 'year':
                    header_map['class_year'] = idx
                elif any(k in h_clean for k in ['class', 'branch', 'department', 'dept', 'trade', 'stream', 'specialization', 'division']) and 'year' not in h_clean and 'fee' not in h_clean:
                    header_map['class'] = idx
                elif 'care of' in h_clean:
                    header_map['care_of'] = idx
                elif 'guardian name' in h_clean:
                    header_map['guardian_name'] = idx
                elif 'guardian mobile' in h_clean:
                    header_map['guardian_mobile'] = idx
                elif 'relationship' in h_clean:
                    header_map['relationship'] = idx
                elif 'guardian address' in h_clean or 'address' in h_clean:
                    header_map['guardian_address'] = idx

            data_rows = rows[1:]
            report = {'success': 0, 'errors': []}
            institute = get_current_institute(request)
            seen_reg_ids_in_batch = set()

            def get_val(row_tuple, key, default_idx=None):
                if key in header_map:
                    col_idx = header_map[key]
                    if col_idx < len(row_tuple):
                        v = row_tuple[col_idx]
                        if v is not None and str(v).strip() != "":
                            return v
                    return None
                if default_idx is not None and default_idx < len(row_tuple):
                    v = row_tuple[default_idx]
                    if v is not None and str(v).strip() != "":
                        return v
                return None

            for row_idx, row in enumerate(data_rows, start=2):
                if not any(row):
                    continue # Skip blank rows

                try:
                    full_name = str(get_val(row, 'full_name', 0) or '').strip()
                    mobile_raw = get_val(row, 'mobile', 1)
                    if isinstance(mobile_raw, (float, int)):
                        mobile = str(int(mobile_raw)).strip()
                    else:
                        mobile = str(mobile_raw or '').strip()

                    email = str(get_val(row, 'email', 2) or '').strip()
                    gender_raw = str(get_val(row, 'gender', 3) or '').strip()
                    dob_raw = get_val(row, 'date_of_birth', 4)
                    religion_raw = str(get_val(row, 'religion', 5) or '').strip()
                    aadhaar_raw = str(get_val(row, 'aadhaar_no', 6) or '').strip()
                    reg_id = str(get_val(row, 'registration_id', 7) or '').strip()
                    doj_raw = get_val(row, 'date_of_join', 8)
                    quota_raw = str(get_val(row, 'admission_quota', 9) or '').strip()
                    session_raw = str(get_val(row, 'academic_session', 10) or '').strip()
                    course_raw = str(get_val(row, 'course', 11) or '').strip()
                    fee_cat_raw = str(get_val(row, 'fee_category', 12) or '').strip()
                    class_raw = str(get_val(row, 'class', 13) or '').strip()
                    class_year_raw = str(get_val(row, 'class_year', 14) or '').strip()
                    joining_period_raw = str(get_val(row, 'joining_period', 15) or '').strip()

                    care_of = str(get_val(row, 'care_of', 16) or '').strip()
                    g_name = str(get_val(row, 'guardian_name', 17) or '').strip()
                    g_mobile_raw = get_val(row, 'guardian_mobile', 18)
                    if isinstance(g_mobile_raw, (float, int)):
                        g_mobile = str(int(g_mobile_raw)).strip()
                    else:
                        g_mobile = str(g_mobile_raw or '').strip()
                    rel = str(get_val(row, 'relationship', 19) or '').strip()
                    g_addr = str(get_val(row, 'guardian_address', 20) or '').strip()

                    if not full_name:
                        report['errors'].append(f"Row {row_idx}: Missing Full Name.")
                        continue

                    if not mobile:
                        mobile = f"STU{row_idx}{datetime.datetime.now().strftime('%M%S')}"

                    if not reg_id:
                        reg_id = f"REG_{mobile}"

                    # Strict Admission Number / Registration ID duplicate validation within this institute
                    if Admission.objects.filter(
                        Q(application__institute=institute) | Q(selected_course__institute=institute),
                        registration_id__iexact=reg_id
                    ).exists() or reg_id in seen_reg_ids_in_batch:
                        report['errors'].append(f"Row {row_idx}: Duplicate Admission number '{reg_id}'. This Admission number already exists in this institute or is duplicated in the file.")
                        continue

                    seen_reg_ids_in_batch.add(reg_id)

                    # Course lookup with flexible fallback
                    course = None
                    if course_raw:
                        course = Course.objects.filter(institute=institute).filter(
                            Q(name__iexact=course_raw) | Q(course_code__iexact=course_raw)
                        ).first()
                        if not course:
                            course = Course.objects.filter(institute=institute).filter(
                                Q(name__icontains=course_raw) | Q(course_code__icontains=course_raw)
                            ).first()
                        if not course:
                            cls_match = Class.objects.filter(institute=institute, name__icontains=course_raw).first()
                            if cls_match and cls_match.course:
                                course = cls_match.course

                    if not course:
                        course = Course.objects.filter(institute=institute).first()

                    if not course:
                        report['errors'].append(f"Row {row_idx}: No course found for institute.")
                        continue

                    # Academic Year lookup
                    year_obj = None
                    if session_raw:
                        year_obj = AcademicYear.objects.filter(institute=institute).filter(
                            Q(name__iexact=session_raw) | Q(id__iexact=session_raw) | Q(name__icontains=session_raw)
                        ).first()
                    if not year_obj:
                        year_obj = AcademicYear.objects.filter(institute=institute, is_active=True).first()

                    # Date of Join parsing
                    if isinstance(doj_raw, (datetime.date, datetime.datetime)):
                        doj_obj = doj_raw.date() if isinstance(doj_raw, datetime.datetime) else doj_raw
                    elif isinstance(doj_raw, (int, float)):
                        try:
                            from openpyxl.utils.datetime import from_excel
                            doj_obj = from_excel(doj_raw).date()
                        except Exception:
                            doj_obj = datetime.date.today()
                    elif doj_raw:
                        doj_str = str(doj_raw).strip()
                        parsed_date = None
                        for fmt in ['%d-%m-%Y', '%Y-%m-%d', '%d/%m/%Y', '%Y/%m/%d', '%d.%m.%Y', '%d-%b-%Y', '%d %b, %Y', '%d %b %Y', '%d %B %Y', '%b %d, %Y', '%d-%m-%y', '%d/%m/%y']:
                            try:
                                parsed_date = datetime.datetime.strptime(doj_str, fmt).date()
                                break
                            except ValueError:
                                pass
                        doj_obj = parsed_date or datetime.date.today()
                    else:
                        doj_obj = datetime.date.today()

                    # Quota
                    admission_quota = quota_raw if quota_raw in ['Merit', 'Management', 'NRI'] else 'Merit'

                    # Fee Category lookup
                    fee_cat_master = None
                    app_fee_cat = None
                    app_fee_type = None
                    if fee_cat_raw:
                        fee_cat_master = FeeCategoryMaster.objects.filter(is_active=True).filter(
                            Q(name__iexact=fee_cat_raw) | Q(name__icontains=fee_cat_raw)
                        ).first()
                        app_fee_cat = FeeCategory.objects.filter(course=course).filter(
                            Q(name__iexact=fee_cat_raw) | Q(name__icontains=fee_cat_raw)
                        ).first()
                        app_fee_type = ApplicationFeeType.objects.filter(form__course=course).filter(
                            Q(name__iexact=fee_cat_raw) | Q(name__icontains=fee_cat_raw)
                        ).first()

                    if not app_fee_cat and course:
                        app_fee_cat = FeeCategory.objects.filter(course=course).first()

                    # Joining Period lookup
                    joining_period_obj = None
                    if joining_period_raw:
                        jp_qs = CourseSubCategory.objects.filter(
                            Q(name__iexact=joining_period_raw) | Q(name__icontains=joining_period_raw)
                        )
                        if course and course.category:
                            jp_qs = jp_qs.filter(category=course.category)
                        joining_period_obj = jp_qs.first()

                    # Class lookup
                    assigned_class = None
                    if class_raw:
                        clean_c = class_raw.strip()
                        c_qs = Class.objects.filter(institute=institute)
                        if course:
                            c_qs_course = c_qs.filter(course=course)
                            if c_qs_course.exists():
                                c_qs = c_qs_course
                        assigned_class = c_qs.filter(Q(name__iexact=clean_c) | Q(name__icontains=clean_c)).first()
                        if not assigned_class:
                            # Try normalized (& vs and, hyphens vs spaces)
                            c_norm = clean_c.replace('&', 'and').replace('-', ' ').strip().lower()
                            for candidate in c_qs:
                                cand_norm = candidate.name.replace('&', 'and').replace('-', ' ').strip().lower()
                                if c_norm in cand_norm or cand_norm in c_norm:
                                    assigned_class = candidate
                                    break
                        if not assigned_class:
                            # Try branch keywords (e.g. electrical, electronics, civil, mechanical, computer)
                            c_words = [w.lower() for w in clean_c.replace('-', ' ').replace('/', ' ').split() if len(w) > 3 and w.lower() not in ['engineering', 'diploma', 'degree', 'regular']]
                            if c_words:
                                for candidate in c_qs:
                                    cand_name_l = candidate.name.lower()
                                    if all(w in cand_name_l for w in c_words):
                                        assigned_class = candidate
                                        break
                    if not assigned_class and course and not class_raw:
                        course_classes = Class.objects.filter(institute=institute, course=course)
                        if course_classes.count() == 1:
                            assigned_class = course_classes.first()

                    # Class Year / Semester lookup
                    assigned_class_year = None
                    if class_year_raw:
                        cy_qs = ClassYear.objects.filter(is_active=True)
                        if assigned_class:
                            cy_qs = cy_qs.filter(class_obj=assigned_class)
                        assigned_class_year = cy_qs.filter(
                            Q(name__iexact=class_year_raw) | Q(name__icontains=class_year_raw)
                        ).first()

                    # Create/get User
                    user, created = User.objects.get_or_create(
                        username=mobile,
                        defaults={'email': email or f"{mobile}@jdt.local", 'role': 'student', 'first_name': full_name}
                    )
                    if not created:
                        if not user.first_name and full_name:
                            user.first_name = full_name
                        user.role = 'student'
                        user.save()

                    # Create Application
                    app = Application.objects.create(
                        student=user,
                        institute=institute,
                        academic_year=year_obj,
                        course=course,
                        selected_fee_type=app_fee_type,
                        status='selected'
                    )

                    # Calculate total fee (app_fee_cat if specified, 0.00 default for imported students)
                    total_fee_val = app_fee_cat.total_fee if app_fee_cat else 0.00

                    # Create Payment record with status 'success' (amount 0.00 for Excel imported students)
                    Payment.objects.get_or_create(
                        application=app,
                        defaults={
                            'amount': 0.00,
                            'status': 'success',
                            'payment_mode': 'CASH',
                            'payment_date': doj_obj
                        }
                    )

                    if isinstance(dob_raw, (datetime.date, datetime.datetime)):
                        dob_str = (dob_raw.date() if isinstance(dob_raw, datetime.datetime) else dob_raw).strftime('%Y-%m-%d')
                    elif isinstance(dob_raw, (int, float)):
                        try:
                            from openpyxl.utils.datetime import from_excel
                            dob_str = from_excel(dob_raw).date().strftime('%Y-%m-%d')
                        except Exception:
                            dob_str = str(dob_raw or '').strip()
                    elif dob_raw:
                        dob_str = str(dob_raw).strip()
                    else:
                        dob_str = ''

                    # Snapshot standard & dynamic field values for application audit & searching
                    standard_field_snapshots = [
                        ("Full Name", full_name),
                        ("Mobile Number", mobile),
                        ("Email Address", email),
                        ("Gender", gender_raw),
                        ("Date of birth", dob_str),
                        ("Religion", religion_raw),
                        ("Aadhaar No.", aadhaar_raw),
                        ("Registration ID", reg_id),
                        ("Date of Join", str(doj_obj)),
                        ("Admission Quota", admission_quota),
                        ("Academic Session", session_raw or (year_obj.name if year_obj else '')),
                        ("Course", course.name if course else course_raw),
                        ("Fee Category", fee_cat_raw),
                        ("Assign Student to Class", assigned_class.name if assigned_class else class_raw),
                        ("Assign Student to Class Year / Semester", assigned_class_year.name if assigned_class_year else class_year_raw),
                        ("Joining Period", joining_period_obj.name if joining_period_obj else joining_period_raw),
                    ]

                    for label, val in standard_field_snapshots:
                        if val:
                            matching_form_field = FormField.objects.filter(form__course=course, label__iexact=label).first()
                            ApplicationFieldValue.objects.create(
                                application=app,
                                field=matching_form_field,
                                field_label=matching_form_field.label if matching_form_field else label,
                                field_type=matching_form_field.field_type if matching_form_field else 'text',
                                value=str(val)
                            )

                    # Save Extra Dynamic Fields if present
                    form_fields = FormField.objects.filter(form__course=course)
                    standard_labels = [s[0].lower() for s in standard_field_snapshots]
                    for f in form_fields:
                        if f.label in field_cols and f.label.lower() not in standard_labels:
                            val = row[field_cols[f.label]]
                            if val is not None:
                                ApplicationFieldValue.objects.create(
                                    application=app,
                                    field=f,
                                    field_label=f.label,
                                    field_type=f.field_type,
                                    value=str(val)
                                )

                    # Create Admission Record
                    Admission.objects.create(
                        application=app,
                        registration_id=reg_id,
                        admission_quota=admission_quota,
                        date_of_join=doj_obj,
                        selected_course=course,
                        joining_period=joining_period_obj,
                        fee_category=app_fee_cat,
                        assigned_fee_category=fee_cat_master,
                        assigned_class=assigned_class,
                        assigned_class_year=assigned_class_year,
                        calculated_fee=total_fee_val,
                        discount_amount=0.00,
                        final_fee=total_fee_val,
                        care_of=care_of,
                        guardian_name=g_name or full_name,
                        guardian_mobile=g_mobile or mobile,
                        relationship=rel or '',
                        guardian_address=g_addr or ''
                    )

                    report['success'] += 1

                except Exception as e:
                    report['errors'].append(f"Row {row_idx}: {str(e)}")

            return JsonResponse({'status': 'success', 'report': report})

        except Exception as e:
            return JsonResponse({'status': 'error', 'message': f"Failed to process file: {str(e)}"}, status=500)

    return JsonResponse({'status': 'error', 'message': 'Invalid method'}, status=405)


# ✅ LOGOUT (COMMON FOR ALL USERS )
def user_logout(request):
    logout(request)
    return redirect('institute_login')

# =========================
# STUDENT LIST & EXPORT
# =========================


@login_required
def student_list_view(request):
    institute = get_current_institute(request)
    admissions = Admission.objects.filter(
        application__institute=institute
    ).select_related(
        'application__student', 'application__academic_year', 'application__course',
        'assigned_class', 'assigned_class_year', 'assigned_fee_category', 'fee_category'
    ).prefetch_related(
        'application__field_values__field',
        'uploaded_documents__uploaded_by'
    )

    # Filters
    form_id = (request.GET.get('form_id') or '').strip() # Search by Admission No / Register Number
    name = (request.GET.get('name') or '').strip()
    q = (request.GET.get('q') or '').strip()
    batch_id = request.GET.get('batch_id')
    course_id = request.GET.get('course_id')
    status_filter = request.GET.get('status')
    class_id = request.GET.get('class_id')
    class_year_id = request.GET.get('class_year_id')
    fee_category_id = request.GET.get('fee_category_id')

    if q:
        q_filter = (
            Q(register_number__icontains=q) |
            Q(registration_id__icontains=q) |
            Q(application__student__first_name__icontains=q) | 
            Q(application__student__last_name__icontains=q) |
            Q(application__student__username__icontains=q) |
            Q(application__field_values__field__is_name_field=True, application__field_values__value__icontains=q) |
            Q(application__field_values__field__label__icontains='name', application__field_values__value__icontains=q)
        )
        clean_q = q.upper().replace('APP-', '').strip()
        if clean_q.isdigit():
            q_filter |= Q(application__id=int(clean_q)) | Q(id=int(clean_q))
        admissions = admissions.filter(q_filter)

    if form_id:
        f_filter = (
            Q(register_number__icontains=form_id) |
            Q(registration_id__icontains=form_id) |
            Q(application__student__first_name__icontains=form_id) |
            Q(application__student__last_name__icontains=form_id) |
            Q(application__student__username__icontains=form_id)
        )
        clean_f = form_id.upper().replace('APP-', '').strip()
        if clean_f.isdigit():
            f_filter |= Q(application__id=int(clean_f)) | Q(id=int(clean_f))
        admissions = admissions.filter(f_filter)
    
    if name:
        name_clean = name.strip()
        admissions = admissions.filter(
            Q(application__student__first_name__icontains=name_clean) | 
            Q(application__student__last_name__icontains=name_clean) |
            Q(application__student__username__icontains=name_clean) |
            Q(register_number__icontains=name_clean) |
            Q(registration_id__icontains=name_clean) |
            Q(application__field_values__field__is_name_field=True, application__field_values__value__icontains=name_clean) |
            Q(application__field_values__field__label__icontains='name', application__field_values__value__icontains=name_clean)
        ).distinct()

    if batch_id:
        admissions = admissions.filter(application__academic_year_id=batch_id)

    if course_id:
        admissions = admissions.filter(application__course_id=course_id)
        
    status_filter = request.GET.get('status')
    if status_filter is None or status_filter == '':
        status_filter = 'active'
    else:
        status_filter = status_filter.strip().lower()

    if status_filter != 'all':
        if status_filter in ['pending', 'selected', 'rejected', 'hold']:
            admissions = admissions.filter(application__status=status_filter)
        else:
            admissions = admissions.filter(status=status_filter)

    if class_id:
        admissions = admissions.filter(assigned_class_id=class_id)

    if class_year_id:
        admissions = admissions.filter(assigned_class_year_id=class_year_id)

    if fee_category_id:
        fee_cat_master = FeeCategoryMaster.objects.filter(id=fee_category_id).first()
        if fee_cat_master:
            admissions = admissions.filter(
                Q(assigned_fee_category_id=fee_category_id) |
                Q(fee_category__name__iexact=fee_cat_master.name) |
                Q(application__selected_fee_type__name__iexact=fee_cat_master.name)
            )

    admissions = admissions.distinct()

    # Context data for filters
    batches = AcademicYear.objects.filter(institute=institute, is_active=True)
    courses = Course.objects.filter(institute=institute)
    
    # Filter classes and class years by the institute and selected academic year (batch) if provided
    classes = Class.objects.filter(institute=institute)
    if batch_id:
        classes = classes.filter(academic_year_id=batch_id)
        
    class_years = ClassYear.objects.filter(class_obj__in=classes, is_active=True)
    if class_id:
        class_years = class_years.filter(class_obj_id=class_id)

    fee_categories = FeeCategoryMaster.objects.filter(is_active=True).order_by('name')

    from django.core.paginator import Paginator
    paginator = Paginator(admissions, 50)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    return render(request, 'institute/student_list.html', {
        'admissions': page_obj,
        'page_obj': page_obj,
        'batches': batches,
        'courses': courses,
        'classes': classes,
        'class_years': class_years,
        'fee_categories': fee_categories,
        'admission_statuses': Admission.ADMISSION_STATUS
    })
@login_required
def update_student_status(request, admission_id):
    admission = get_object_or_404(Admission, id=admission_id, application__institute=get_current_institute(request))
    
    new_status = request.POST.get('status') or request.GET.get('status')
    reason = request.POST.get('reason') or request.POST.get('deletion_reason') or request.GET.get('reason', '').strip()

    if new_status in dict(Admission.ADMISSION_STATUS):
        old_status = admission.status
        admission.status = new_status
        if reason:
            admission.status_reason = reason
        admission.save()
        
        # If moving to Trash, create entry in TrashedStudent trust table for backend archiving
        if new_status == 'trashed':
            archived_info = {
                'registration_id': admission.registration_id,
                'student_name': admission.application.display_name,
                'mobile': admission.application.student.username,
                'email': admission.application.student.email,
                'course': admission.selected_course.name if admission.selected_course else None,
                'date_of_join': str(admission.date_of_join) if admission.date_of_join else None,
                'guardian_name': admission.guardian_name,
                'guardian_mobile': admission.guardian_mobile,
                'care_of': admission.care_of,
                'deletion_reason': reason,
                'deleted_by': request.user.username,
            }
            TrashedStudent.objects.create(
                admission=admission,
                registration_id=admission.registration_id or f"ADM_{admission.id}",
                student_name=admission.application.display_name or admission.application.student.username,
                mobile=admission.application.student.username,
                email=admission.application.student.email,
                course_name=admission.selected_course.name if admission.selected_course else "N/A",
                institute_name=admission.application.institute.name if admission.application.institute else "N/A",
                deletion_reason=reason or "Moved to Trash",
                deleted_by=request.user,
                archived_data=json.dumps(archived_info)
            )

        if old_status != new_status:
            from .models import log_activity
            log_activity(
                user=request.user,
                module="Admissions",
                activity=f"Updated status of student {admission.application.display_name} from {old_status} to {new_status} (Reason: {reason or 'none'})",
                institute=admission.application.institute
            )
            try:
                send_admission_status_email(admission, new_status)
            except Exception:
                pass
            
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or (hasattr(request, 'is_ajax') and request.is_ajax()):
            return JsonResponse({'status': 'success', 'message': f"Student status updated to {new_status}"})

        messages.success(request, f"Status updated for {admission.application.student.first_name or admission.application.student.username}")
        return redirect(request.META.get('HTTP_REFERER', 'student_list'))
    
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or (hasattr(request, 'is_ajax') and request.is_ajax()):
        return JsonResponse({'status': 'error', 'message': 'Invalid status'}, status=400)
    return redirect('student_list')

@login_required
def export_students_excel(request):
    institute = get_current_institute(request)
    admissions = Admission.objects.filter(application__institute=institute).select_related(
        'application__student', 'application__academic_year', 'application__course',
        'fee_category', 'assigned_fee_category', 'assigned_class', 'assigned_class_year',
        'joining_period', 'selected_course'
    ).prefetch_related(
        'application__field_values', 'application__field_values__field'
    )
    # Apply same filters as list view
    form_id = request.GET.get('form_id')
    name = request.GET.get('name')
    batch_id = request.GET.get('batch_id')
    course_id = request.GET.get('course_id')
    class_id = request.GET.get('class_id')
    class_year_id = request.GET.get('class_year_id')
    fee_category_id = request.GET.get('fee_category_id')
    status_filter = request.GET.get('status')
    if status_filter is None or status_filter == '':
        status_filter = 'active'
    else:
        status_filter = status_filter.strip().lower()

    if status_filter != 'all':
        if status_filter in ['pending', 'selected', 'rejected', 'hold']:
            admissions = admissions.filter(application__status=status_filter)
        else:
            admissions = admissions.filter(status=status_filter)

    if form_id:
        admissions = admissions.filter(Q(register_number__icontains=form_id) | Q(registration_id__icontains=form_id))
    
    if name:
        name_clean = name.strip()
        admissions = admissions.filter(
            Q(application__student__first_name__icontains=name_clean) | 
            Q(application__student__username__icontains=name_clean) |
            Q(application__field_values__field__is_name_field=True, application__field_values__value__icontains=name_clean) |
            Q(application__field_values__field__label__icontains='name', application__field_values__value__icontains=name_clean)
        ).distinct()
        
    if batch_id:
        admissions = admissions.filter(application__academic_year_id=batch_id)
        
    if course_id:
        admissions = admissions.filter(application__course_id=course_id)

    if class_id:
        admissions = admissions.filter(assigned_class_id=class_id)

    if class_year_id:
        admissions = admissions.filter(assigned_class_year_id=class_year_id)

    if fee_category_id:
        fee_cat_master = FeeCategoryMaster.objects.filter(id=fee_category_id).first()
        if fee_cat_master:
            admissions = admissions.filter(
                Q(assigned_fee_category_id=fee_category_id) |
                Q(fee_category__name__iexact=fee_cat_master.name) |
                Q(application__selected_fee_type__name__iexact=fee_cat_master.name)
            )

    admissions = admissions.distinct()
    wb = Workbook()
    ws = wb.active
    ws.title = "Student Registry"

    headers = [
        "Admission No.", "Date of join", "Quota", "Full Name", "Academic Year", "Gender", "DOB",
        "Religion", "Caste/Community", "Category(SC/ST/OBC)", "Payment category", "Student E-mail",
        "Student Mobile No.", "Aadhar Card Number", "Course", "Division", "Class(Sem/Year)",
        # Address Details
        "Permanent House Name/No", "Permanent Location", "Permanent Post", "Permanent Pin Code", 
        "Permanent Nationality", "Permanent State", "Permanent District",
        "Communication House Name/No", "Communication Location", "Communication Post", 
        "Communication Pin Code", "Communication Nationality", "Communication State", "Communication District",
        # Family Details
        "Father Name", "Father Mobile No.", "Mother Name", "Mother Mobile", 
        "Guardian Name", "Guardian Mobile No.", "Relationship with child", "Guardian Address"
    ]
    ws.append(headers)

    for adm in admissions:
        app = adm.application
        field_map = {}
        if app:
            for fv in app.field_values.all():
                lbl = (fv.field.label if fv.field else fv.field_label) or ''
                val = (fv.value or '').strip()
                if val:
                    field_map[lbl.strip().lower()] = val

        def get_fv(*keywords, exclude=None):
            for kw in keywords:
                kw_l = kw.lower()
                if kw_l in field_map:
                    return field_map[kw_l]
            for lbl_l, v in field_map.items():
                if exclude and any(ex in lbl_l for ex in exclude):
                    continue
                if any(kw.lower() in lbl_l for kw in keywords):
                    return v
            return ""

        perm_house = get_fv("Permanent House", "Permanent House Name", "House Name", "House No") or get_fv("Permanent Address", "Address")
        perm_loc = get_fv("Permanent Location", "Location", "Street")
        perm_post = get_fv("Permanent Post", "Post Office", "Post")
        perm_pin = get_fv("Permanent Pin", "Permanent Pincode", "Pin Code", "Pincode", "PIN")
        perm_nat = get_fv("Permanent Nationality", "Nationality") or "Indian"
        perm_state = get_fv("Permanent State", "State") or "Kerala"
        perm_dist = get_fv("Permanent District", "District")

        comm_house = get_fv("Communication House", "Address Communication", "Communication Address") or perm_house
        comm_loc = get_fv("Communication Location") or perm_loc
        comm_post = get_fv("Communication Post") or perm_post
        comm_pin = get_fv("Communication Pin", "Communication Pincode") or perm_pin
        comm_nat = get_fv("Communication Nationality") or perm_nat
        comm_state = get_fv("Communication State") or perm_state
        comm_dist = get_fv("Communication District") or perm_dist

        father_name = get_fv("Father Name", "Name of Father", "Father's Name") or get_fv("Name of Father/Guardian") or (adm.guardian_name if "father" in (adm.relationship or '').lower() else "")
        father_mobile = get_fv("Father Mobile", "Mobile (Father)", "Father's Mobile") or get_fv("Mobile (Father/Guardian)") or (adm.guardian_mobile if "father" in (adm.relationship or '').lower() else "")

        guardian_addr = adm.guardian_address or get_fv("Guardian Address") or perm_house

        row = [
            adm.registration_id or adm.register_number or (f"APP-{app.id}" if app else ""),
            adm.date_of_join.strftime('%Y-%m-%d') if adm.date_of_join else get_fv("Date of Join", "Date of Admission", "doj"),
            adm.admission_quota or get_fv("Admission Quota", "Quota") or "Merit",
            (app.display_name if app else "") or (app.student.first_name if app and app.student else "") or get_fv("Full Name", "Student Name", "Applicant Name", "Name"),
            (app.academic_year.name if app and app.academic_year else "") or get_fv("Academic Session", "Academic Year"),
            get_fv("Gender") or (getattr(app.student, 'gender', '') if app and app.student else ""),
            get_fv("Date of birth", "Date of Birth", "DOB", "Birth") or (app.student.date_of_birth.strftime('%Y-%m-%d') if app and app.student and getattr(app.student, 'date_of_birth', None) else ""),
            get_fv("Religion"),
            get_fv("Caste", "Community", "Caste/Community"),
            get_fv("Category", "Reservation", "Category(SC/ST/OBC)"),
            adm.assigned_fee_category.name if adm.assigned_fee_category else (adm.fee_category.name if adm.fee_category else get_fv("Fee Category")),
            (app.student_email if app else "") or (app.student.email if app and app.student and not app.student.email.endswith('@jdt.local') else "") or get_fv("e-mail", "Email Address", "Email"),
            (app.student_mobile if app else "") or (app.student.mobile_number if app and app.student and getattr(app.student, 'mobile_number', None) else "") or get_fv("Mobile Number", "Mobile", "Student Mobile", "Phone") or (app.student.username if app and app.student and app.student.username.isdigit() else ""),
            get_fv("Aadhaar No.", "Aadhaar", "Aadhar", "Adhar", "UID"),
            (adm.selected_course.name if adm.selected_course else (app.course.name if app and app.course else "")) or get_fv("Course"),
            (adm.assigned_class.name if adm.assigned_class else "") or get_fv("Assign Student to Class", "Division", "Class"),
            (adm.assigned_class_year.name if adm.assigned_class_year else (adm.joining_period.name if adm.joining_period else "")) or get_fv("Assign Student to Class Year / Semester", "Class Year", "Semester", "Class"),
            # Permanent Address
            perm_house,
            perm_loc,
            perm_post,
            perm_pin,
            perm_nat,
            perm_state,
            perm_dist,
            # Communication Address
            comm_house,
            comm_loc,
            comm_post,
            comm_pin,
            comm_nat,
            comm_state,
            comm_dist,
            # Family Details
            father_name,
            father_mobile,
            get_fv("Mother Name", "Name of Mother", "Mother's Name"),
            get_fv("Mother Mobile", "Mother's Mobile", "Mobile (Mother)"),
            adm.guardian_name or get_fv("Guardian Name", "Name of Guardian", "Name of Father/Guardian", "Care Of"),
            adm.guardian_mobile or get_fv("Guardian Mobile", "Mobile (Father/Guardian)", "Guardian Phone"),
            adm.relationship or get_fv("Relationship", "Relationship with child") or "Guardian",
            guardian_addr
        ]
        ws.append(row)

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="Students_{institute.name.replace(" ", "_")}.xlsx"'
    wb.save(response)
    return response


# =========================
# ✅ ACADEMIC RELATIONSHIP PORTAL
# =========================

@login_required
def manage_notices(request):
    if request.user.role != 'institute' and not request.user.is_staff:
        return redirect('/')
    
    institute = get_current_institute(request)
    if not institute:
        messages.error(request, "No Institute context found.")
        return redirect('/')

    notices = NoticeBoard.objects.filter(institute=institute)
    
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'add':
            title = request.POST.get('title')
            NoticeBoard.objects.create(
                institute=institute,
                title=title,
                content=request.POST.get('content'),
                course_id=request.POST.get('course') or None,
                assigned_class_id=request.POST.get('assigned_class') or None,
                file_attachment=request.FILES.get('file')
            )
            from .models import log_activity
            log_activity(
                user=request.user,
                module="Academic Announcements",
                activity=f"Created notice: '{title}'",
                institute=institute
            )
            messages.success(request, "Notice posted successfully.")
        elif action == 'delete':
            notice_id = request.POST.get('notice_id')
            NoticeBoard.objects.filter(id=notice_id, institute=institute).delete()
            from .models import log_activity
            log_activity(
                user=request.user,
                module="Academic Announcements",
                activity=f"Deleted notice ID: {notice_id}",
                institute=institute
            )
            messages.success(request, "Notice deleted.")
        return redirect('manage_notices')

    courses = Course.objects.filter(institute=institute)
    classes = Class.objects.filter(institute=institute)
    
    return render(request, 'institute/manage_notices.html', {
        'notices': notices,
        'courses': courses,
        'classes': classes
    })


@login_required
def manage_timetables(request):
    if request.user.role != 'institute' and not request.user.is_staff:
        return redirect('/')
        
    institute = get_current_institute(request)
    if not institute:
        return redirect('/')
    classes = Class.objects.filter(institute=institute).select_related('course', 'timetable')
    
    if request.method == 'POST':
        class_id = request.POST.get('class_id')
        image = request.FILES.get('timetable_image')
        
        if class_id and image:
            assigned_class = get_object_or_404(Class, id=class_id, institute=institute)
            timetable, created = Timetable.objects.get_or_create(assigned_class=assigned_class)
            timetable.image_file = image
            timetable.save()
            from .models import log_activity
            log_activity(
                user=request.user,
                module="Academic Announcements",
                activity=f"Uploaded timetable for class: {assigned_class.name}",
                institute=institute
            )
            messages.success(request, f"Timetable updated for {assigned_class.name}")
        return redirect('manage_timetables')
        
    return render(request, 'institute/manage_timetables.html', {'classes': classes})


@login_required
def enter_academic_results(request):
    if request.user.role != 'institute' and not request.user.is_staff:
        return redirect('/')
        
    institute = get_current_institute(request)
    if not institute:
        return redirect('/')
    
    classes = Class.objects.filter(institute=institute)
    periods = CourseSubCategory.objects.all()
    
    selected_class = None
    selected_period = None
    selected_subject = None
    students = []
    subjects = []

    if request.GET.get('class_id'):
        selected_class = Class.objects.filter(id=request.GET.get('class_id')).first()
        if selected_class:
            subjects = selected_class.subjects.all()
            if not subjects.exists():
                subjects = Subject.objects.filter(
                    Q(classes=selected_class) | Q(course=selected_class.course)
                ).distinct()
            students = Admission.objects.filter(
                Q(assigned_class=selected_class) | Q(assigned_class__isnull=True, selected_course=selected_class.course)
            ).exclude(status='trashed').select_related('application__student')

    if request.GET.get('period_id'):
        selected_period = get_object_or_404(CourseSubCategory, id=request.GET.get('period_id'))

    if request.GET.get('subject_id'):
        selected_subject = get_object_or_404(Subject, id=request.GET.get('subject_id'), institute=institute)

    if request.method == 'POST':
        # Bulk save results
        subject_id = request.POST.get('subject_id')
        period_id = request.POST.get('period_id')
        
        for key, value in request.POST.items():
            if key.startswith('marks_'):
                admission_id = key.replace('marks_', '')
                marks = value
                remarks = request.POST.get(f'remarks_{admission_id}')
                
                if marks:
                    admission = Admission.objects.get(id=admission_id)
                    AcademicResult.objects.update_or_create(
                        admission=admission,
                        subject_id=subject_id,
                        period_id=period_id,
                        defaults={
                            'marks_obtained': marks,
                            'remarks': remarks
                        }
                    )
        messages.success(request, "Academic results saved successfully.")
        from .models import log_activity
        log_activity(
            user=request.user,
            module="Academics",
            activity=f"Saved academic results for class: {selected_class.name if selected_class else 'n/a'}, subject ID: {subject_id}, period ID: {period_id}",
            institute=institute
        )
        return redirect(f"{request.path}?class_id={selected_class.id}&period_id={period_id}&subject_id={subject_id}")

    return render(request, 'institute/enter_results.html', {
        'classes': classes,
        'periods': periods,
        'subjects': subjects,
        'students': students,
        'selected_class': selected_class,
        'selected_period': selected_period,
        'selected_subject': selected_subject
    })

# =========================
# PAYMENT DETAILS
# =========================
from django.core.paginator import Paginator
from applications.models import Payment

@login_required
def payment_list_view(request):
    institute = get_current_institute(request)
    if not institute:
        return HttpResponse("Unauthorized", status=401)
        
    # Filter payments for this institute
    payments = Payment.objects.filter(application__institute=institute).select_related(
        'application__student', 'application__course'
    ).order_by('-created_at')
    
    # Search and Filter
    search_query = request.GET.get('q', '')
    date_from = request.GET.get('date_from', '')
    date_to = request.GET.get('date_to', '')
    status_filter = request.GET.get('status', 'all')
    
    if search_query:
        payments = payments.filter(
            Q(application__student__first_name__icontains=search_query) |
            Q(application__student__username__icontains=search_query) |
            Q(gateway_transaction_id__icontains=search_query) |
            Q(id__icontains=search_query)
        )
        
    if date_from:
        payments = payments.filter(created_at__date__gte=date_from)
    if date_to:
        payments = payments.filter(created_at__date__lte=date_to)
    if status_filter and status_filter != 'all':
        payments = payments.filter(status=status_filter)
        
    # Pagination
    paginator = Paginator(payments, 10) # 10 per page
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)
    
    return render(request, 'institute/payment_list.html', {
        'page_obj': page_obj,
        'search_query': search_query,
        'date_from': date_from,
        'date_to': date_to,
        'status_filter': status_filter
    })

@login_required
def export_payments_excel(request):
    institute = get_current_institute(request)
    if not institute:
        return HttpResponse("Unauthorized", status=401)
        
    payments = Payment.objects.filter(application__institute=institute).select_related('application__student')
    
    search_query = request.GET.get('q', '')
    date_from = request.GET.get('date_from', '')
    date_to = request.GET.get('date_to', '')
    status_filter = request.GET.get('status', 'all')
    
    if search_query:
        payments = payments.filter(
            Q(application__student__first_name__icontains=search_query) |
            Q(application__student__username__icontains=search_query) |
            Q(gateway_transaction_id__icontains=search_query) |
            Q(application__id__icontains=search_query)
        ).distinct()

    if date_from:
        payments = payments.filter(created_at__date__gte=date_from)
    if date_to:
        payments = payments.filter(created_at__date__lte=date_to)
    if status_filter and status_filter != 'all':
        payments = payments.filter(status=status_filter)

    wb = Workbook()
    ws = wb.active
    ws.title = "Student Payments"

    headers = ['Form Number', 'Student Name', 'Mobile No.', 'Payment Status', 'Amount', 'Payment Mode', 'Gateway Transaction ID', 'Payment Date']
    ws.append(headers)

    for payment in payments:
        student_name = payment.application.display_name
        student_mobile = payment.application.student_mobile
        created_at_str = payment.payment_date.strftime('%Y-%m-%d') if payment.payment_date else (payment.created_at.strftime('%Y-%m-%d %H:%M') if payment.created_at else '')
        status_display = dict(Payment._meta.get_field('status').choices).get(payment.status, payment.status).title()
        
        ws.append([
            str(payment.application.id),
            student_name,
            student_mobile,
            status_display,
            float(payment.amount),
            payment.payment_mode or '-',
            payment.gateway_transaction_id or '-',
            created_at_str
        ])

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="Payment_Details_{institute.name}.xlsx"'
    wb.save(response)
    return response


# Helper to convert numbers to words (Rupees and Paise)
def num_to_words(n):
    try:
        n = float(n)
    except (ValueError, TypeError):
        return ""
    
    units = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten",
             "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen"]
    tens = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]

    def _convert_below_thousand(num):
        word = ""
        if num >= 100:
            word += units[num // 100] + " Hundred "
            num %= 100
        if num >= 20:
            word += tens[num // 10] + " "
            num %= 10
        if num > 0:
            word += units[num] + " "
        return word

    rupees = int(n)
    paise = int(round((n - rupees) * 100))

    if rupees == 0:
        words = "Zero"
    else:
        words = ""
        cr = rupees // 10000000
        rupees %= 10000000
        lakh = rupees // 100000
        rupees %= 100000
        thousand = rupees // 1000
        rupees %= 1000
        hundreds = rupees

        if cr > 0:
            words += _convert_below_thousand(cr).strip() + " Crore "
        if lakh > 0:
            words += _convert_below_thousand(lakh).strip() + " Lakh "
        if thousand > 0:
            words += _convert_below_thousand(thousand).strip() + " Thousand "
        if hundreds > 0:
            words += _convert_below_thousand(hundreds).strip() + " "

    res = words.strip() + " Rupees"
    if paise > 0:
        res += " and " + _convert_below_thousand(paise).strip() + " Paise"
    res += " Only"
    return res


def generate_receipt_number(institute=None):
    """
    Generates receipt numbers in the format INSTITUTE_CODE/1,
    incrementing sequentially for each institute independently.
    """
    import re
    if not institute:
        from .models import Institute
        institute = Institute.objects.first()

    raw_code = (institute.code if institute and institute.code else "REC").strip()
    prefix = f"{raw_code}/"

    # Query all fee payment receipts for this institute starting with prefix
    existing_rcpts = StudentFeePayment.objects.filter(
        Q(admission__application__institute=institute) | Q(admission__selected_course__institute=institute),
        receipt_number__startswith=prefix
    ).values_list('receipt_number', flat=True).distinct()

    max_num = 0
    for r in existing_rcpts:
        if r and r.startswith(prefix):
            suffix = r[len(prefix):].strip()
            nums = re.findall(r'^\d+', suffix)
            if nums:
                val = int(nums[0])
                if val > max_num:
                    max_num = val

    return f"{raw_code}/{max_num + 1}"


def find_duplicate_institute_receipt(institute, receipt_number):
    """
    Returns an existing active (non-cancelled) StudentFeePayment in the same institute
    that already uses `receipt_number` (case-insensitive, trimmed), or None if unique.
    """
    if not institute or not receipt_number:
        return None
    rcpt_clean = str(receipt_number).strip()
    if not rcpt_clean:
        return None
    return StudentFeePayment.objects.filter(
        Q(admission__application__institute=institute) | Q(admission__selected_course__institute=institute),
        receipt_number__iexact=rcpt_clean,
        is_cancelled=False,
    ).select_related('admission__application').first()


def ensure_receipt_numbers():
    # 1. Normalize any legacy TRF- or DEMAND-TRF- receipt numbers to institute code format (e.g. TT/3)
    legacy_trf = StudentFeePayment.objects.filter(
        Q(receipt_number__startswith='TRF-') | Q(receipt_number__startswith='DEMAND-TRF-')
    ).order_by('id')
    
    if legacy_trf.exists():
        batch_map = {}
        for p in legacy_trf:
            parts = p.receipt_number.split('-')
            ts_key = parts[-1] if parts[-1].isdigit() else str(p.payment_date)
            key = (p.admission_id, ts_key)
            if key not in batch_map:
                batch_map[key] = []
            batch_map[key].append(p)
            
        for key, p_list in batch_map.items():
            first_p = p_list[0]
            inst = None
            if first_p.admission and first_p.admission.application:
                inst = first_p.admission.application.institute
            elif first_p.admission and first_p.admission.selected_course:
                inst = first_p.admission.selected_course.institute
            new_rcpt = generate_receipt_number(inst)
            for p in p_list:
                p.receipt_number = new_rcpt
                p.save(update_fields=['receipt_number'])

    # 2. Assign receipt numbers to any unassigned payments
    unassigned = StudentFeePayment.objects.filter(Q(receipt_number__isnull=True) | Q(receipt_number=''))
    if unassigned.exists():
        for p in unassigned:
            if not p.receipt_number:
                same_batch = StudentFeePayment.objects.filter(
                    admission=p.admission,
                    payment_date=p.payment_date,
                    reference_no=p.reference_no,
                    created_at__gte=p.created_at - datetime.timedelta(seconds=5),
                    created_at__lte=p.created_at + datetime.timedelta(seconds=5)
                ).filter(receipt_number__isnull=False).first()
                if same_batch and same_batch.receipt_number:
                    p.receipt_number = same_batch.receipt_number
                else:
                    inst = None
                    if p.admission and p.admission.application:
                        inst = p.admission.application.institute
                    elif p.admission and p.admission.selected_course:
                        inst = p.admission.selected_course.institute
                    p.receipt_number = generate_receipt_number(inst)
                p.save(update_fields=['receipt_number'])


def group_payments_by_receipt(payments_qs):
    ensure_receipt_numbers()
    receipt_dict = {}
    receipt_order = []
    
    for payment in payments_qs:
        rcpt_id = payment.receipt_number or f"REC-{payment.id}"
        group_key = (rcpt_id, payment.admission_id, payment.is_cancelled)
        if group_key not in receipt_dict:
            adm = payment.admission
            class_name = "--"
            class_year_name = "--"
            fee_cat_name = "General"
            if adm:
                if adm.assigned_class:
                    class_name = adm.assigned_class.name
                if adm.assigned_class_year:
                    class_year_name = adm.assigned_class_year.name
                elif adm.joining_period:
                    class_year_name = adm.joining_period.name
                elif adm.assigned_class and getattr(adm.assigned_class, 'period', None):
                    class_year_name = adm.assigned_class.period.name
                if adm.assigned_fee_category:
                    fee_cat_name = adm.assigned_fee_category.name

            if payment.fee_head and payment.fee_head.fee_structure:
                fs = payment.fee_head.fee_structure
                if fs.class_year:
                    class_year_name = fs.class_year.name
                if fs.class_obj:
                    class_name = fs.class_obj.name
                if fs.fee_category:
                    fee_cat_name = fs.fee_category.name

            receipt_dict[group_key] = {
                'receipt_number': rcpt_id,
                'admission': payment.admission,
                'admission_id': payment.admission_id,
                'class_name': class_name,
                'class_year_name': class_year_name,
                'fee_category_name': fee_cat_name,
                'payment_date': payment.payment_date,
                'payment_mode': payment.payment_mode,
                'payment_mode_display': payment.get_payment_mode_display(),
                'reference_no': payment.reference_no,
                'remarks': payment.remarks,
                'is_cancelled': payment.is_cancelled,
                'cancelled_at': payment.cancelled_at,
                'cancellation_reason': payment.cancellation_reason,
                'created_at': payment.created_at,
                'payments': [],
                'fee_items': [],
                'total_amount_paid': 0.0,
                'total_fine_paid': 0.0,
                'discount_amount': 0.0,
                'discount_reason': getattr(payment, 'discount_reason', '') or getattr(payment.admission, 'discount_reason', '') or '',
                'grand_total': 0.0,
            }
            receipt_order.append(group_key)
        
        g = receipt_dict[group_key]
        if payment.is_cancelled:
            g['is_cancelled'] = True
            g['cancelled_at'] = payment.cancelled_at
            g['cancellation_reason'] = payment.cancellation_reason

        g['payments'].append(payment)
        fee_name = payment.fee_head.fee_type.name
        p_disc = float(getattr(payment, 'discount_amount', 0.0) or 0.0)
        if p_disc == 0.0 and payment.remarks and '[Discount: ' in payment.remarks:
            try:
                p_disc = float(payment.remarks.split('[Discount: ')[1].split(']')[0])
            except Exception:
                p_disc = 0.0
        g['discount_amount'] += p_disc

        p_reason = getattr(payment, 'discount_reason', '') or ''
        if not p_reason and hasattr(payment, 'display_discount_reason'):
            p_reason = payment.display_discount_reason
        if p_reason and p_reason != '-' and not g.get('discount_reason'):
            g['discount_reason'] = p_reason

        if payment.reference_no != 'ROLLOVER-DEMAND' or (float(payment.amount_paid) > 0 or float(payment.fine_paid) > 0):
            g['fee_items'].append({
                'name': fee_name,
                'amount_paid': float(payment.amount_paid),
                'fine_paid': float(payment.fine_paid),
                'total': float(payment.amount_paid) + float(payment.fine_paid)
            })
        g['total_amount_paid'] += float(payment.amount_paid)
        g['total_fine_paid'] += float(payment.fine_paid)
        g['grand_total'] += (float(payment.amount_paid) + float(payment.fine_paid))
        if payment.reference_no and not g['reference_no']:
            g['reference_no'] = payment.reference_no
        if payment.remarks and not g['remarks']:
            g['remarks'] = payment.remarks

    grouped_list = []
    for rcpt_id in receipt_order:
        g = receipt_dict[rcpt_id]
        if not g['fee_items'] and g['payments']:
            g['fee_items'].append({
                'name': g['payments'][0].fee_head.fee_type.name,
                'amount_paid': float(g['payments'][0].amount_paid),
                'fine_paid': float(g['payments'][0].fine_paid),
                'total': float(g['payments'][0].amount_paid) + float(g['payments'][0].fine_paid)
            })
        g['fee_types_str'] = ", ".join(item['name'] for item in g['fee_items'])
        if not g.get('discount_reason'):
            if g.get('discount_amount', 0) > 0 and g.get('admission') and getattr(g['admission'], 'discount_reason', None):
                g['discount_reason'] = g['admission'].discount_reason
            else:
                g['discount_reason'] = '--'
        g['display_discount_reason'] = g['discount_reason']
        grouped_list.append(g)
        
    return grouped_list


@login_required
def receipt_list(request):
    institute = get_current_institute(request)
    from django.utils import timezone
    
    academic_years = AcademicYear.objects.filter(institute=institute, is_active=True).order_by('-name')
    courses = Course.objects.filter(institute=institute).order_by('name')
    categories = CourseCategory.objects.all().order_by('name')
    
    selected_year = request.GET.get('year', '')
    selected_course = request.GET.get('course', '')
    selected_category = request.GET.get('category', '')
    status_filter = request.GET.get('status', 'active')
    search_query = request.GET.get('q', '').strip()
    date_from = request.GET.get('date_from', '')
    date_to = request.GET.get('date_to', '')
    
    payments = StudentFeePayment.objects.filter(
        admission__application__institute=institute
    ).select_related(
        'admission', 'admission__application', 'admission__application__student',
        'admission__selected_course', 'admission__assigned_class', 'fee_head', 'fee_head__fee_type'
    ).order_by('-created_at', '-id')
    
    if selected_year:
        payments = payments.filter(admission__application__academic_year_id=selected_year)
    if selected_course:
        payments = payments.filter(admission__selected_course_id=selected_course)
    if selected_category:
        payments = payments.filter(admission__selected_course__category_id=selected_category)
    if status_filter == 'active':
        payments = payments.filter(is_cancelled=False)
    elif status_filter == 'cancelled':
        payments = payments.filter(is_cancelled=True)
        
    if date_from:
        payments = payments.filter(payment_date__gte=date_from)
    if date_to:
        payments = payments.filter(payment_date__lte=date_to)
        
    if search_query:
        clean_q = search_query.strip()
        raw_q = clean_q.lstrip('#').strip()
        search_filter = (
            Q(receipt_number__icontains=clean_q) |
            Q(receipt_number__icontains=raw_q) |
            Q(admission__registration_id__icontains=clean_q) |
            Q(admission__register_number__icontains=clean_q) |
            Q(admission__application__student__first_name__icontains=clean_q) |
            Q(admission__application__student__last_name__icontains=clean_q) |
            Q(admission__application__student__username__icontains=clean_q) |
            Q(reference_no__icontains=clean_q)
        )
        digits_only = clean_q.upper().replace('APP-', '').replace('#', '').strip()
        if digits_only.isdigit():
            search_filter |= Q(admission__application__id=int(digits_only)) | Q(admission__id=int(digits_only))
        payments = payments.filter(search_filter)
        
    grouped = group_payments_by_receipt(payments)
    
    total_overall_amount = sum(float(r['grand_total']) for r in grouped if not r.get('is_cancelled'))
    
    paginator = Paginator(grouped, 20)
    page_number = request.GET.get('page', 1)
    page_obj = paginator.get_page(page_number)
    
    total_page_amount = sum(float(r['grand_total']) for r in page_obj.object_list if not r.get('is_cancelled'))
    
    context = {
        'receipts': page_obj.object_list,
        'page_obj': page_obj,
        'total_overall_amount': total_overall_amount,
        'total_page_amount': total_page_amount,
        'academic_years': academic_years,
        'courses': courses,
        'categories': categories,
        'selected_year': selected_year,
        'selected_course': selected_course,
        'selected_category': selected_category,
        'status_filter': status_filter,
        'search_query': search_query,
        'date_from': date_from,
        'date_to': date_to,
    }
    return render(request, 'institute/receipt_list.html', context)


@login_required
def cancel_fee_receipt(request, receipt_number):
    if not (request.user.is_superuser or request.user.has_privilege('perm_cancel_fee_receipt')):
        messages.error(request, "Permission Denied: You do not have privilege to cancel fee receipts.")
        return redirect(request.META.get('HTTP_REFERER', 'receipt_list'))

    institute = get_current_institute(request)
    if request.method == 'POST':
        reason = request.POST.get('cancellation_reason', 'Cancelled by administrator').strip()
        admission_id = clean_id_param(request.POST.get('admission_id') or request.GET.get('admission_id'))
        payments = StudentFeePayment.objects.filter(
            receipt_number=receipt_number,
            admission__application__institute=institute
        )
        if admission_id:
            payments = payments.filter(admission_id=admission_id)
        if payments.exists():
            payments.update(
                is_cancelled=True,
                cancelled_at=timezone.now(),
                cancellation_reason=reason
            )
            log_activity(
                user=request.user,
                module="Fee Management",
                activity=f"Cancelled receipt #{receipt_number}. Reason: {reason}",
                institute=institute
            )
            messages.success(request, f"Receipt #{receipt_number} has been cancelled successfully.")
        else:
            messages.error(request, f"Receipt #{receipt_number} not found.")
            
    next_url = request.POST.get('next', request.META.get('HTTP_REFERER', '/institute/receipts/'))
    return redirect(next_url)


# =============================================================================
# STUDENT FEE MANAGEMENT VIEWS & DUES ROLLOVER
# =============================================================================
def get_student_previous_year_dues(admission, current_academic_year, institute):
    """
    Computes total previous year dues and a detailed item breakdown for a student.
    Only checks academic years chronologically prior to current_academic_year.
    Excludes the active/current academic year and any heads that are 'Previous Year Dues / Arrears'.
    """
    total_prev_due = 0.0
    prev_dues_list = []
    
    if not admission or not current_academic_year or not admission.selected_course:
        return 0.0, []
        
    all_inst_years = list(AcademicYear.objects.filter(institute=institute).order_by('start_date', 'id'))
    curr_idx = next((i for i, y in enumerate(all_inst_years) if y.id == current_academic_year.id), None)
    if curr_idx is not None:
        other_years = all_inst_years[:curr_idx]
    else:
        other_years = [y for y in all_inst_years if y.start_date < current_academic_year.start_date]

    if not other_years:
        return 0.0, []

    from academics.models import StudentAcademicYearFee
    for prev_yr in other_years:
        prev_year_fee = StudentAcademicYearFee.objects.filter(admission=admission, academic_year=prev_yr).first()
        prev_cat = prev_year_fee.assigned_fee_category if prev_year_fee else admission.assigned_fee_category
        prev_disc = prev_year_fee.custom_discount_percentage if (prev_year_fee and prev_year_fee.custom_discount_percentage is not None) else admission.custom_discount_percentage
        prev_cls = prev_year_fee.assigned_class if (prev_year_fee and prev_year_fee.assigned_class) else admission.assigned_class
        prev_cy = prev_year_fee.assigned_class_year if (prev_year_fee and prev_year_fee.assigned_class_year) else admission.assigned_class_year

        prev_struct = FeeStructure.objects.filter(
            academic_year=prev_yr,
            institute=institute,
            course=admission.selected_course,
            fee_category=prev_cat
        )
        if prev_cls:
            prev_struct = prev_struct.filter(class_obj=prev_cls)
        if prev_cy:
            prev_struct = prev_struct.filter(class_year=prev_cy)
        prev_struct = prev_struct.first()
        
        if prev_struct:
            for phead in prev_struct.heads.filter(is_active=True).exclude(fee_type__name="Previous Year Dues / Arrears"):
                p_disc_pct = prev_disc if (prev_disc is not None and phead.fee_type.is_discountable) else (prev_cat.discount_percentage if (prev_cat and phead.fee_type.is_discountable) else 0)
                p_disc_amt = float(phead.amount) * (1 - float(p_disc_pct or 0) / 100)
                p_payments = StudentFeePayment.objects.filter(admission=admission, fee_head=phead, is_cancelled=False)
                p_paid = sum(float(p.amount_paid) for p in p_payments)
                p_head_disc = 0.0
                for p in p_payments:
                    if p.remarks and '[Discount: ' in p.remarks:
                        try:
                            p_head_disc += float(p.remarks.split('[Discount: ')[1].split(']')[0])
                        except Exception:
                            pass
                p_refunds = sum(float(item.amount) for item in FeeRefundRequestItem.objects.filter(
                    refund_request__admission=admission, refund_request__status='approved', fee_type=phead.fee_type
                ))
                p_net_paid = max(0.0, p_paid - p_refunds)
                p_due = max(0.0, p_disc_amt - p_head_disc - p_net_paid)
                if p_due > 0.01:
                    total_prev_due += p_due
                    prev_dues_list.append({
                        'year': prev_yr.name,
                        'year_obj': prev_yr,
                        'head': phead.fee_type.name,
                        'fee_head_obj': phead,
                        'due': p_due
                    })
                    
    return total_prev_due, prev_dues_list


def get_student_current_year_due(admission, current_academic_year, institute):
    """
    Computes total pending fee due for a student in the specified current academic year.
    """
    if not admission or not current_academic_year or not admission.selected_course:
        return 0.0
    from academics.models import StudentAcademicYearFee
    current_year_fee = StudentAcademicYearFee.objects.filter(admission=admission, academic_year=current_academic_year).first()
    curr_cat = current_year_fee.assigned_fee_category if current_year_fee else admission.assigned_fee_category
    curr_cy = current_year_fee.assigned_class_year if current_year_fee else admission.assigned_class_year
    curr_cls = current_year_fee.assigned_class if (current_year_fee and current_year_fee.assigned_class) else (admission.assigned_class or (curr_cy.class_obj if curr_cy else None))
    curr_disc = current_year_fee.custom_discount_percentage if (current_year_fee and current_year_fee.custom_discount_percentage is not None) else admission.custom_discount_percentage

    if not curr_cls or not curr_cy or not curr_cat:
        return 0.0
    struct = FeeStructure.objects.filter(
        academic_year=current_academic_year,
        institute=institute,
        course=admission.selected_course,
        class_obj=curr_cls,
        class_year=curr_cy,
        fee_category=curr_cat
    ).first()
    if not struct:
        return 0.0
    total_due = 0.0
    for head in struct.heads.filter(is_active=True):
        if head.fee_type.name == "Previous Year Dues / Arrears":
            rollover_records = StudentFeePayment.objects.filter(
                admission=admission, fee_head=head, reference_no='ROLLOVER-DEMAND', is_cancelled=False
            )
            head_demand = 0.0
            for r in rollover_records:
                if r.remarks and '[Transferred Due: ' in r.remarks:
                    try:
                        head_demand += float(r.remarks.split('[Transferred Due: ')[1].split(']')[0])
                    except Exception:
                        pass
            payments = StudentFeePayment.objects.filter(admission=admission, fee_head=head, is_cancelled=False).exclude(reference_no='ROLLOVER-DEMAND')
            paid = sum(float(p.amount_paid) for p in payments)
            total_due += max(0.0, head_demand - paid)
        else:
            disc_pct = curr_disc if (curr_disc is not None and head.fee_type.is_discountable) else (curr_cat.discount_percentage if (curr_cat and head.fee_type.is_discountable) else 0)
            disc_amt = float(head.amount) * (1 - float(disc_pct or 0) / 100)
            payments = StudentFeePayment.objects.filter(admission=admission, fee_head=head, is_cancelled=False).exclude(reference_no='ROLLOVER-DEMAND')
            paid = sum(float(p.amount_paid) for p in payments)
            disc = 0.0
            for p in payments:
                if p.remarks and '[Discount: ' in p.remarks:
                    try:
                        disc += float(p.remarks.split('[Discount: ')[1].split(']')[0])
                    except Exception:
                        pass
            refunds = sum(float(item.amount) for item in FeeRefundRequestItem.objects.filter(
                refund_request__admission=admission, refund_request__status='approved', fee_type=head.fee_type
            ))
            head_demand = max(0.0, disc_amt - disc)
            net_paid = max(0.0, paid - refunds)
            total_due += max(0.0, head_demand - net_paid)
    return total_due


@login_required
def transfer_previous_year_dues(request):
    """
    Transfers uncleared dues from previous academic sessions to the current academic session.
    Supported for both single student (via admission_id) and bulk selection (via selected_admission_ids).
    Allows discount/concession deduction with reason and logs into TransferredFee table.
    """
    if request.method != 'POST':
        messages.error(request, "Invalid request method.")
        return redirect('due_report')
        
    institute = get_current_institute(request)
    admission_id = request.POST.get('admission_id')
    selected_ids_str = request.POST.get('selected_admission_ids', '')
    source_academic_year_id = clean_id_param(request.POST.get('source_academic_year_id'))
    
    try:
        discount_amount = max(0.0, float(request.POST.get('discount_amount', 0.0) or 0.0))
    except (ValueError, TypeError):
        discount_amount = 0.0
    discount_reason = request.POST.get('discount_reason', '').strip()
    
    admission_ids = []
    if admission_id:
        admission_ids.append(admission_id)
    elif selected_ids_str:
        admission_ids = [aid.strip() for aid in selected_ids_str.split(',') if aid.strip().isdigit()]
        
    if not admission_ids:
        messages.error(request, "No students selected for due rollover.")
        return redirect(request.META.get('HTTP_REFERER') or 'due_report')
        
    success_transfers = 0
    total_transferred_amount = 0.0
    total_discounts_given = 0.0
    
    from django.db import transaction
    from academics.models import TransferredFee
    
    with transaction.atomic():
        arrear_fee_type, _ = FeeType.objects.get_or_create(
            name="Previous Year Dues / Arrears",
            defaults={
                'description': "Transferred arrears/outstanding balance from previous academic session",
                'is_discountable': False,
                'is_active': True
            }
        )
        
        current_academic_year = AcademicYear.objects.filter(
            institute=institute, is_active=True
        ).order_by('-name').first() or AcademicYear.objects.filter(institute=institute).order_by('-name').first()
        
        for aid in admission_ids:
            adm = Admission.objects.filter(id=aid, application__institute=institute).first()
            if not adm:
                continue
                
            active_class = adm.assigned_class or (adm.assigned_class_year.class_obj if adm.assigned_class_year else None)
            if not active_class or not adm.assigned_class_year or not adm.assigned_fee_category:
                continue
                
            current_structure = FeeStructure.objects.filter(
                academic_year=current_academic_year,
                institute=institute,
                course=adm.selected_course,
                class_obj=active_class,
                class_year=adm.assigned_class_year,
                fee_category=adm.assigned_fee_category
            ).first()
            
            if not current_structure:
                current_structure = FeeStructure.objects.filter(
                    academic_year=current_academic_year,
                    institute=institute,
                    course=adm.selected_course,
                    class_obj=active_class
                ).first()
                if not current_structure:
                    continue
                
            arrear_head = current_structure.heads.filter(fee_type=arrear_fee_type).first()
            if not arrear_head:
                arrear_head = FeeHead.objects.create(
                    fee_structure=current_structure,
                    fee_type=arrear_fee_type,
                    amount=0.00,
                    start_date=datetime.date.today(),
                    due_date=datetime.date.today() + datetime.timedelta(days=30),
                    fine_amount=0.00,
                    is_active=True
                )
                
            total_prev_due, prev_dues_list = get_student_previous_year_dues(adm, current_academic_year, institute)
            if total_prev_due <= 0.01:
                continue
                
            if source_academic_year_id:
                filtered_list = [item for item in prev_dues_list if str(item['year_obj'].id) == str(source_academic_year_id)]
                if filtered_list:
                    prev_dues_list = filtered_list
                    total_prev_due = sum(item['due'] for item in prev_dues_list)
                    
            source_year = prev_dues_list[0]['year_obj'] if prev_dues_list else (adm.application.academic_year or current_academic_year)
            
            student_discount = min(discount_amount, total_prev_due) if len(admission_ids) == 1 else 0.0
            net_transferred = max(0.0, total_prev_due - student_discount)
            
            inst_obj = adm.application.institute if (adm.application and adm.application.institute) else (adm.selected_course.institute if adm.selected_course else institute)
            trf_rcpt_no = generate_receipt_number(inst_obj)

            for item in prev_dues_list:
                p_head = item['fee_head_obj']
                due_amt = item['due']
                
                disc_note = f" [Discount: ₹{student_discount:.2f} - {discount_reason}]" if student_discount > 0 else ""
                StudentFeePayment.objects.create(
                    admission=adm,
                    fee_head=p_head,
                    amount_paid=due_amt,
                    fine_paid=0.00,
                    payment_mode='cash',
                    reference_no=f"ROLLOVER-{current_academic_year.id}",
                    receipt_number=trf_rcpt_no,
                    remarks=f"[Transferred to {current_academic_year.name}]{disc_note} Transferred to current academic year"
                )
                
            disc_demand_note = f" (Original Past Due: ₹{total_prev_due:.2f}, Discount Concession: ₹{student_discount:.2f} - {discount_reason})" if student_discount > 0 else ""
            StudentFeePayment.objects.create(
                admission=adm,
                fee_head=arrear_head,
                amount_paid=0.00,
                fine_paid=0.00,
                payment_mode='cash',
                reference_no='ROLLOVER-DEMAND',
                receipt_number=trf_rcpt_no,
                remarks=f"[Transferred Due: {net_transferred:.2f}] Carried over from {source_year.name}{disc_demand_note}"
            )
            
            TransferredFee.objects.create(
                institute=institute,
                admission=adm,
                source_academic_year=source_year,
                target_academic_year=current_academic_year,
                original_due_amount=total_prev_due,
                discount_amount=student_discount,
                discount_reason=discount_reason,
                transferred_amount=net_transferred,
                status='approved',
                remarks=f"Transferred from {source_year.name} to {current_academic_year.name}. Reason: {discount_reason or 'Arrear Rollover'}",
                transferred_by=request.user if request.user.is_authenticated else None
            )
            
            success_transfers += 1
            total_transferred_amount += net_transferred
            total_discounts_given += student_discount
            
    if success_transfers > 0:
        disc_msg = f" (Total Discounts Granted: ₹{total_discounts_given:.2f})" if total_discounts_given > 0 else ""
        messages.success(request, f"Successfully transferred ₹{total_transferred_amount:.2f} of previous year dues into current academic year {current_academic_year.name} for {success_transfers} student(s){disc_msg}.")
    else:
        messages.warning(request, "No eligible previous year dues were found to transfer for the selected student(s).")
        
    return redirect(request.META.get('HTTP_REFERER') or 'due_report')


# =============================================================================
# STUDENT FEE MANAGEMENT VIEWS
# =============================================================================
@login_required
def manage_student_fees(request, admission_id):
    institute = get_current_institute(request)
    admission = Admission.objects.filter(id=admission_id).select_related('application__institute', 'selected_course__institute').first()
    if not admission:
        raise Http404("No Admission matches the given query.")

    adm_institute = admission.application.institute if admission.application else (admission.selected_course.institute if admission.selected_course else None)
    accessible = request.user.get_accessible_institutes() if hasattr(request.user, 'get_accessible_institutes') else ([request.user.institute] if getattr(request.user, 'institute', None) else [])

    if not (request.user.is_superuser or (adm_institute and adm_institute in accessible) or (adm_institute == institute)):
        raise Http404("You do not have permission to access students from this institute.")

    if adm_institute and (request.user.is_superuser or adm_institute in accessible):
        institute = adm_institute
    
    # Multi-Year Academic Year Filter
    academic_year_id = request.GET.get('academic_year_id')
    institute_academic_years = AcademicYear.objects.filter(institute=institute).order_by('-name')
    current_academic_year = AcademicYear.objects.filter(institute=institute, is_active=True).order_by('-name').first() or institute_academic_years.first()
    
    if academic_year_id:
        active_academic_year = AcademicYear.objects.filter(id=academic_year_id, institute=institute).first() or current_academic_year
    else:
        # Load active academic year by default
        active_academic_year = current_academic_year

    if request.method == 'POST':
        class_year_id = request.POST.get('class_year_id')
        fee_category_id = request.POST.get('fee_category_id')
        custom_discount = request.POST.get('custom_discount')
        selected_ay_id = request.POST.get('academic_year_id')
        
        target_ay = None
        if selected_ay_id:
            target_ay = AcademicYear.objects.filter(id=selected_ay_id, institute=institute).first()
        if not target_ay:
            target_ay = active_academic_year or current_academic_year
            
        cy_obj = ClassYear.objects.filter(id=class_year_id).select_related('class_obj').first() if class_year_id else None
        fcm_obj = FeeCategoryMaster.objects.filter(id=fee_category_id).first() if fee_category_id else None
        
        custom_disc_val = None
        if custom_discount:
            try:
                custom_disc_val = float(custom_discount)
            except ValueError:
                pass
                
        # 1. Save or update PER ACADEMIC YEAR fee assignment only
        # Crucial: Do NOT modify admission.assigned_class or admission.assigned_class_year!
        # Those remain strictly what was tagged at the time of student registration so student profile is never altered.
        from academics.models import StudentAcademicYearFee
        if target_ay:
            assigned_cls = cy_obj.class_obj if cy_obj else admission.assigned_class
            StudentAcademicYearFee.objects.update_or_create(
                admission=admission,
                academic_year=target_ay,
                defaults={
                    'assigned_class': assigned_cls,
                    'assigned_class_year': cy_obj,
                    'assigned_fee_category': fcm_obj,
                    'custom_discount_percentage': custom_disc_val,
                }
            )

        st_name = admission.student_name if hasattr(admission, 'student_name') else (admission.application.display_name if admission.application else 'Student')
        messages.success(request, f"Fee assignment updated for {st_name} ({target_ay.name if target_ay else ''})")
        redirect_url = reverse('manage_student_fees', args=[admission_id])
        if target_ay:
            redirect_url += f"?academic_year_id={target_ay.id}"
        return redirect(redirect_url)
        
    # Fetch year-specific fee assignment for active_academic_year
    from academics.models import StudentAcademicYearFee
    year_fee_assignment = StudentAcademicYearFee.objects.filter(
        admission=admission,
        academic_year=active_academic_year
    ).select_related('assigned_class', 'assigned_class_year', 'assigned_fee_category').first()

    if year_fee_assignment:
        effective_class_year = year_fee_assignment.assigned_class_year
        effective_fee_category = year_fee_assignment.assigned_fee_category
        effective_custom_discount = year_fee_assignment.custom_discount_percentage
        effective_class = year_fee_assignment.assigned_class or (effective_class_year.class_obj if effective_class_year else admission.assigned_class)
    else:
        # Fallback to admission defaults if no year-specific record exists yet
        effective_class_year = admission.assigned_class_year
        effective_fee_category = admission.assigned_fee_category
        effective_custom_discount = admission.custom_discount_percentage
        effective_class = admission.assigned_class or (effective_class_year.class_obj if effective_class_year else None)

    # Allow previewing/displaying demanding fees when switching Assign Class Year / Semester or Fee Category
    preview_class_year_id = clean_id_param(request.GET.get('class_year_id'))
    preview_fee_category_id = clean_id_param(request.GET.get('fee_category_id'))
    if preview_class_year_id:
        preview_cy = ClassYear.objects.filter(
            id=preview_class_year_id,
            class_obj__course=admission.selected_course
        ).select_related('class_obj').first() or ClassYear.objects.filter(
            id=preview_class_year_id
        ).select_related('class_obj').first()
        if preview_cy:
            effective_class_year = preview_cy
            effective_class = preview_cy.class_obj or effective_class
            if not preview_fee_category_id:
                has_matching_struct = bool(
                    effective_fee_category and FeeStructure.objects.filter(
                        academic_year=active_academic_year,
                        institute=institute,
                        course=admission.selected_course,
                        class_obj=effective_class,
                        class_year=effective_class_year,
                        fee_category=effective_fee_category
                    ).exists()
                )
                if not has_matching_struct:
                    existing_pay_cat = StudentFeePayment.objects.filter(
                        admission=admission,
                        is_cancelled=False,
                        fee_head__fee_structure__academic_year=active_academic_year,
                        fee_head__fee_structure__class_year=effective_class_year,
                        fee_head__fee_structure__fee_category__isnull=False
                    ).exclude(reference_no='ROLLOVER-DEMAND').select_related(
                        'fee_head__fee_structure__fee_category'
                    ).first()
                    if existing_pay_cat:
                        effective_fee_category = existing_pay_cat.fee_head.fee_structure.fee_category
                    else:
                        any_struct = FeeStructure.objects.filter(
                            academic_year=active_academic_year,
                            institute=institute,
                            course=admission.selected_course,
                            class_obj=effective_class,
                            class_year=effective_class_year
                        ).select_related('fee_category').first()
                        if any_struct and any_struct.fee_category:
                            effective_fee_category = any_struct.fee_category

    if preview_fee_category_id:
        preview_fc = FeeCategoryMaster.objects.filter(id=preview_fee_category_id).first()
        if preview_fc:
            effective_fee_category = preview_fc

    all_class_years = ClassYear.objects.filter(class_obj__course=admission.selected_course, is_active=True).select_related('class_obj')
    class_years = all_class_years

    # Fee structures for dynamic matrix
    course_fee_structures = FeeStructure.objects.filter(
        institute=institute,
        course=admission.selected_course
    ).select_related('academic_year', 'class_obj', 'class_year', 'fee_category')

    structure_matrix = []
    for fs in course_fee_structures:
        structure_matrix.append({
            'academic_year_id': fs.academic_year_id,
            'class_year_id': fs.class_year_id,
            'class_year_name': f"{fs.class_year.name} ({fs.class_obj.name})" if fs.class_year and fs.class_obj else (fs.class_year.name if fs.class_year else ""),
            'class_id': fs.class_obj_id,
            'class_name': fs.class_obj.name if fs.class_obj else "",
            'fee_category_id': fs.fee_category_id,
            'fee_category_name': fs.fee_category.name if fs.fee_category else "",
            'discount_percentage': float(fs.fee_category.discount_percentage) if fs.fee_category else 0.0,
        })
    import json
    structure_matrix_json = json.dumps(structure_matrix)

    all_class_years_data = [{
        'id': cy.id,
        'name': f"{cy.name} ({cy.class_obj.name})" if cy.class_obj else cy.name,
        'class_id': cy.class_obj_id,
    } for cy in all_class_years]
    all_class_years_json = json.dumps(all_class_years_data)

    all_fee_categories = FeeCategoryMaster.objects.filter(is_active=True).order_by('name')
    all_fee_categories_data = [{
        'id': fcm.id,
        'name': fcm.name,
        'discount_percentage': float(fcm.discount_percentage)
    } for fcm in all_fee_categories]
    all_fee_categories_json = json.dumps(all_fee_categories_data)

    # Filter fee categories for active selection
    tagged_cat_ids = course_fee_structures.filter(
        academic_year=active_academic_year,
        class_year=effective_class_year
    ).values_list('fee_category_id', flat=True).distinct()
    if tagged_cat_ids.exists():
        fee_categories = FeeCategoryMaster.objects.filter(id__in=tagged_cat_ids, is_active=True)
    else:
        fee_categories = all_fee_categories

    is_previous_year = bool(current_academic_year and active_academic_year and active_academic_year.id != current_academic_year.id)
    current_year_due = get_student_current_year_due(admission, current_academic_year, institute) if is_previous_year else 0.0

    # Mapped Fee Structure
    fee_heads_data = []
    total_demand = 0.0
    total_collected = 0.0
    total_pending = 0.0
    total_fine = 0.0
    
    if effective_class and effective_class_year and effective_fee_category:
        structure = FeeStructure.objects.filter(
            academic_year=active_academic_year,
            institute=institute,
            course=admission.selected_course,
            class_obj=effective_class,
            class_year=effective_class_year,
            fee_category=effective_fee_category
        ).first()
        
        if structure:
            heads = structure.heads.filter(is_active=True)
            for head in heads:
                # Transferred Arrears head special handling
                if head.fee_type.name == "Previous Year Dues / Arrears":
                    rollover_records = StudentFeePayment.objects.filter(
                        admission=admission,
                        fee_head=head,
                        reference_no='ROLLOVER-DEMAND',
                        is_cancelled=False
                    )
                    arrear_demand = 0.0
                    for r in rollover_records:
                        if r.remarks and '[Transferred Due: ' in r.remarks:
                            try:
                                arrear_demand += float(r.remarks.split('[Transferred Due: ')[1].split(']')[0])
                            except Exception:
                                pass
                    discounted_amount = arrear_demand
                    discount_pct = 0
                    has_fine = False
                    fine_amt = 0.0
                    payments = StudentFeePayment.objects.filter(admission=admission, fee_head=head, is_cancelled=False).exclude(reference_no='ROLLOVER-DEMAND')
                    if arrear_demand <= 0.01 and not payments.exists():
                        continue
                else:
                    if head.fee_type.is_discountable:
                        discount_pct = effective_custom_discount if effective_custom_discount is not None else (effective_fee_category.discount_percentage if effective_fee_category else 0)
                        discount_pct = discount_pct or 0
                    else:
                        discount_pct = 0
                    
                    discounted_amount = float(head.amount) * (1 - float(discount_pct) / 100)
                    has_fine = False
                    fine_amt = 0.0
                    if datetime.date.today() > head.due_date:
                        has_fine = True
                        fine_amt = float(head.fine_amount)
                    payments = StudentFeePayment.objects.filter(admission=admission, fee_head=head, is_cancelled=False).exclude(reference_no='ROLLOVER-DEMAND')
                
                paid_fee = sum(float(p.amount_paid) for p in payments)
                paid_fine = sum(float(p.fine_paid) for p in payments)
                
                # Approved refunds for this specific FeeType
                approved_head_refunds = sum(float(item.amount) for item in FeeRefundRequestItem.objects.filter(
                    refund_request__admission=admission,
                    refund_request__status='approved',
                    fee_type=head.fee_type
                ))
                
                # Check head discount from payments remarks
                head_discount = 0.0
                for p in payments:
                    if p.remarks and '[Discount: ' in p.remarks:
                        try:
                            head_discount += float(p.remarks.split('[Discount: ')[1].split(']')[0])
                        except Exception:
                            pass

                # Fee demand is reduced by head discounts/concessions, not by refunds
                effective_demand = max(0.0, discounted_amount - head_discount)
                net_paid_fee = max(0.0, paid_fee - approved_head_refunds)
                pending_fee = max(0.0, effective_demand - net_paid_fee)
                pending_fine = fine_amt - paid_fine if has_fine else 0.0
                
                total_for_head = effective_demand + fine_amt
                total_paid_for_head = net_paid_fee + paid_fine
                total_pending_for_head = pending_fee + pending_fine
                
                fee_heads_data.append({
                    'head': head,
                    'discounted_amount': discounted_amount,
                    'effective_demand': effective_demand,
                    'discount_pct': discount_pct,
                    'head_discount': head_discount,
                    'fine_amount': fine_amt,
                    'paid_fee': paid_fee,
                    'refunded_fee': approved_head_refunds,
                    'net_paid_fee': net_paid_fee,
                    'paid_fine': paid_fine,
                    'pending_fee': max(0.0, pending_fee),
                    'pending_fine': max(0.0, pending_fine),
                    'total': total_for_head,
                    'total_paid': total_paid_for_head,
                    'total_pending': max(0.0, total_pending_for_head)
                })
                
                total_demand += effective_demand
                total_collected += net_paid_fee
                total_pending += max(0.0, pending_fee)
                total_fine += paid_fine

    # Calculate previous year dues if any using unified helper (relative to active ongoing academic year)
    previous_dues_total, prev_year_dues_list = get_student_previous_year_dues(admission, current_academic_year, institute)

    # Total discounts given
    total_discounts_given = sum(item.get('head_discount', 0.0) for item in fee_heads_data)
    total_concessions = sum(
        max(0.0, float(item['head'].amount) - item['discounted_amount'])
        for item in fee_heads_data if item['head'].fee_type.name != 'Previous Year Dues / Arrears'
    )
    total_all_discounts = total_discounts_given + total_concessions

    # Fetch total approved refunds for overall summary metrics
    approved_refund_reqs = FeeRefundRequest.objects.filter(
        admission=admission,
        status='approved'
    ).prefetch_related('items__fee_type').order_by('-approved_at', '-requested_at')
    
    total_refunded = sum(float(r.amount) for r in approved_refund_reqs)
                
    raw_history = StudentFeePayment.objects.filter(admission=admission).exclude(reference_no='ROLLOVER-DEMAND').select_related('fee_head__fee_type', 'fee_head__fee_structure').order_by('-created_at')
    if active_academic_year:
        raw_history = raw_history.filter(
            Q(fee_head__fee_structure__academic_year=active_academic_year) |
            Q(fee_head__fee_structure__isnull=True)
        )
    payments_history = group_payments_by_receipt(raw_history)

    # Append approved refund transactions into the Student Fee Ledger history
    for ref in approved_refund_reqs:
        fee_types_str = ", ".join(item.fee_type.name for item in ref.items.all()) or "Fee Refund"
        rcpt_no = ref.receipt_number or f"RFND-{ref.id:05d}"
        payments_history.append({
            'receipt_number': rcpt_no,
            'admission': admission,
            'payment_date': ref.approved_at.date() if ref.approved_at else ref.requested_at.date(),
            'payment_mode': 'REFUND',
            'payment_mode_display': 'Approved Refund',
            'reference_no': f"RFND-REQ-#{ref.id}",
            'remarks': ref.reason,
            'is_cancelled': False,
            'is_refund': True,
            'refund_obj': ref,
            'payments': [],
            'fee_items': [],
            'fee_types_str': fee_types_str,
            'total_amount_paid': float(ref.amount),
            'total_fine_paid': 0.0,
            'grand_total': float(ref.amount),
            'created_at': ref.approved_at or ref.requested_at
        })
    
    payments_history.sort(key=lambda x: x.get('created_at') or x.get('payment_date'), reverse=True)
    
    return render(request, 'institute/manage_student_fees.html', {
        'admission': admission,
        'class_years': class_years,
        'fee_categories': fee_categories,
        'fee_heads_data': fee_heads_data,
        'total_demand': total_demand,
        'total_collected': total_collected,
        'total_pending': total_pending,
        'total_refunded': total_refunded,
        'total_fine_collected': total_fine,
        'total_discounts_given': total_discounts_given,
        'total_concessions': total_concessions,
        'total_all_discounts': total_all_discounts,
        'payments_history': payments_history,
        'active_academic_year': active_academic_year,
        'institute_academic_years': institute_academic_years,
        'selected_academic_year_id': academic_year_id,
        'is_previous_year': is_previous_year,
        'current_academic_year': current_academic_year,
        'current_year_due': current_year_due,
        'previous_dues_total': previous_dues_total,
        'prev_year_dues_list': prev_year_dues_list,
        'today_date': datetime.date.today().strftime('%Y-%m-%d'),
        'effective_class_year': effective_class_year,
        'effective_fee_category': effective_fee_category,
        'effective_custom_discount': effective_custom_discount,
        'effective_class': effective_class,
        'all_class_years': all_class_years,
        'structure_matrix_json': structure_matrix_json,
        'all_class_years_json': all_class_years_json,
        'all_fee_categories_json': all_fee_categories_json,
    })


@login_required
def collect_student_fee(request, admission_id, head_id):
    admission = Admission.objects.filter(id=admission_id).select_related('application__institute', 'selected_course__institute').first()
    if not admission:
        raise Http404("No Admission matches the given query.")
    adm_institute = admission.application.institute if admission.application else (admission.selected_course.institute if admission.selected_course else None)
    accessible = request.user.get_accessible_institutes() if hasattr(request.user, 'get_accessible_institutes') else ([request.user.institute] if getattr(request.user, 'institute', None) else [])
    if not (request.user.is_superuser or (adm_institute and adm_institute in accessible) or (adm_institute == get_current_institute(request))):
        raise Http404("You do not have permission to access students from this institute.")
    head = get_object_or_404(FeeHead, id=head_id)
    
    if request.method == 'POST':
        amount_paid = request.POST.get('amount_paid', 0)
        fine_paid = request.POST.get('fine_paid', 0)
        include_fine = request.POST.get('include_fine', '1')
        payment_mode = request.POST.get('payment_mode', 'cash')
        reference_no = request.POST.get('reference_no', '')
        remarks = request.POST.get('remarks', '')
        payment_date_str = request.POST.get('payment_date', '').strip()
        manual_rcpt_no = request.POST.get('manual_receipt_no', '').strip()
        discount_amount = request.POST.get('discount_amount', 0)
        discount_reason = request.POST.get('discount_reason', '').strip()
        
        try:
            amt_val = float(amount_paid) if amount_paid else 0.0
            fine_val = float(fine_paid) if (fine_paid and include_fine != '0') else 0.0
            disc_val = float(discount_amount) if discount_amount else 0.0

            if amt_val <= 0 and fine_val <= 0 and disc_val <= 0:
                messages.warning(request, "No fee amount or fine was selected for collection.")
                redirect_url = reverse('manage_student_fees', args=[admission_id])
                if head.fee_structure and head.fee_structure.academic_year:
                    redirect_url += f"?academic_year_id={head.fee_structure.academic_year.id}"
                return redirect(redirect_url)
            
            inst = admission.application.institute if admission.application else admission.selected_course.institute
            if manual_rcpt_no:
                existing_pay = find_duplicate_institute_receipt(inst, manual_rcpt_no)
                if existing_pay:
                    existing_name = existing_pay.admission.application.display_name if existing_pay.admission and existing_pay.admission.application else "another student"
                    existing_reg = existing_pay.admission.registration_id if existing_pay.admission else ""
                    messages.error(
                        request,
                        f"Duplicate Receipt Number: '#{manual_rcpt_no}' is already used in {inst.name} (Student: {existing_name}{f' - ID: {existing_reg}' if existing_reg else ''}). Please enter a unique receipt number."
                    )
                    redirect_url = reverse('manage_student_fees', args=[admission_id])
                    if head.fee_structure and head.fee_structure.academic_year:
                        redirect_url += f"?academic_year_id={head.fee_structure.academic_year.id}"
                    return redirect(redirect_url)
            rcpt_no = manual_rcpt_no if manual_rcpt_no else generate_receipt_number(inst)
            
            if payment_date_str:
                try:
                    p_date = datetime.datetime.strptime(payment_date_str, '%Y-%m-%d').date()
                except Exception:
                    p_date = datetime.date.today()
            else:
                p_date = datetime.date.today()
                
            if disc_val > 0 or discount_reason:
                if disc_val > 0:
                    remarks = f"{remarks} [Discount: {disc_val:.2f}]".strip()
                    admission.discount_amount = float(admission.discount_amount or 0.0) + disc_val
                if discount_reason:
                    admission.discount_reason = discount_reason
                admission.save()
            
            StudentFeePayment.objects.create(
                admission=admission,
                fee_head=head,
                amount_paid=amt_val,
                fine_paid=fine_val,
                discount_amount=disc_val,
                discount_reason=discount_reason or (admission.discount_reason if disc_val > 0 else ""),
                payment_mode=payment_mode,
                reference_no=reference_no,
                receipt_number=rcpt_no,
                remarks=remarks,
                payment_date=p_date
            )
            
            from .models import log_activity
            log_activity(
                user=request.user,
                module="Fee Management",
                activity=f"Collected ₹{amt_val:.2f} (Fine: ₹{fine_val:.2f}, Discount: ₹{disc_val:.2f}) for student {admission.application.display_name} (Fee Head: {head.fee_type.name})",
                institute=admission.application.institute
            )
            
            messages.success(request, f"Payment of ₹{amt_val + fine_val} recorded successfully! Receipt #{rcpt_no}")
        except Exception as e:
            messages.error(request, f"Error processing payment: {str(e)}")
            
    redirect_url = reverse('manage_student_fees', args=[admission_id])
    if head.fee_structure and head.fee_structure.academic_year:
        redirect_url += f"?academic_year_id={head.fee_structure.academic_year.id}"
        if head.fee_structure.class_year_id:
            redirect_url += f"&class_year_id={head.fee_structure.class_year_id}"
        if head.fee_structure.fee_category_id:
            redirect_url += f"&fee_category_id={head.fee_structure.fee_category_id}"
    return redirect(redirect_url)


@login_required
def print_fee_receipt(request, receipt_number):
    institute = get_current_institute(request)
    if not institute and request.user.is_staff:
        institute = Institute.objects.first()

    payments = StudentFeePayment.objects.filter(
        receipt_number=receipt_number
    ).select_related(
        'admission__application__student',
        'admission__selected_course',
        'admission__assigned_class',
        'admission__assigned_class_year',
        'fee_head__fee_type',
        'fee_head__fee_structure__class_year',
        'fee_head__fee_structure__class_obj',
        'fee_head__fee_structure__fee_category',
        'fee_head__fee_structure__academic_year'
    )

    if institute:
        payments = payments.filter(
            Q(admission__application__institute=institute) | Q(admission__selected_course__institute=institute)
        )
    elif getattr(request.user, 'role', '') == 'student':
        payments = payments.filter(admission__application__student=request.user)

    admission_id = clean_id_param(request.GET.get('admission_id'))
    if admission_id:
        payments = payments.filter(admission_id=admission_id)
    else:
        first_adm_id = payments.values_list('admission_id', flat=True).first()
        if first_adm_id:
            payments = payments.filter(admission_id=first_adm_id)

    if payments.filter(is_cancelled=False).exists():
        payments = payments.filter(is_cancelled=False)

    if not payments.exists():
        messages.error(request, f"Receipt #{receipt_number} not found.")
        return redirect('student_list')

    first_payment = payments.first()
    admission = first_payment.admission
    app = admission.application
    if not institute:
        institute = app.institute if app else admission.selected_course.institute

    fee_items = []
    grand_total = 0.0

    for p in payments:
        amt = float(p.amount_paid)
        if amt > 0:
            fee_items.append({
                'particulars': p.fee_head.fee_type.name,
                'amount': amt,
                'rs': int(amt),
                'ps': int(round((amt - int(amt)) * 100))
            })
            grand_total += amt

        fine = float(p.fine_paid)
        if fine > 0:
            fee_items.append({
                'particulars': f"Fine ({p.fee_head.fee_type.name})",
                'amount': fine,
                'rs': int(fine),
                'ps': int(round((fine - int(fine)) * 100))
            })
            grand_total += fine

    total_rs = int(grand_total)
    total_ps = int(round((grand_total - total_rs) * 100))
    amount_in_words = num_to_words(grand_total)

    collected_class_years = []
    collected_classes = []
    collected_academic_years = []
    for p in payments:
        if p.fee_head and p.fee_head.fee_structure:
            fs = p.fee_head.fee_structure
            if fs.class_year and fs.class_year.name and fs.class_year.name not in collected_class_years:
                collected_class_years.append(fs.class_year.name)
            if fs.class_obj and fs.class_obj.name and fs.class_obj.name not in collected_classes:
                collected_classes.append(fs.class_obj.name)
            if fs.academic_year and fs.academic_year.name and fs.academic_year.name not in collected_academic_years:
                collected_academic_years.append(fs.academic_year.name)

    if collected_class_years:
        year_sem = ", ".join(collected_class_years)
    elif admission.assigned_class_year:
        year_sem = admission.assigned_class_year.name
    elif admission.joining_period:
        year_sem = admission.joining_period.name
    else:
        year_sem = ""

    if collected_classes:
        assigned_class_name = ", ".join(collected_classes)
    elif admission.assigned_class:
        assigned_class_name = admission.assigned_class.name
    elif admission.selected_course:
        assigned_class_name = admission.selected_course.name
    elif app and app.course:
        assigned_class_name = app.course.name
    else:
        assigned_class_name = ""

    academic_year_name = ", ".join(collected_academic_years) if collected_academic_years else (
        app.academic_year.name if app and app.academic_year else ""
    )
    course_name = admission.selected_course.name if admission.selected_course else (app.course.name if app and app.course else "")
    is_cancelled = any(p.is_cancelled for p in payments)

    if year_sem and academic_year_name and academic_year_name not in year_sem:
        year_sem_display = f"{year_sem} ({academic_year_name})"
    elif year_sem:
        year_sem_display = year_sem
    elif academic_year_name:
        year_sem_display = academic_year_name
    else:
        year_sem_display = "--"

    context = {
        'receipt_number': receipt_number,
        'payments': payments,
        'first_payment': first_payment,
        'admission': admission,
        'app': app,
        'institute': institute,
        'fee_items': fee_items,
        'grand_total': grand_total,
        'total_rs': total_rs,
        'total_ps': f"{total_ps:02d}",
        'amount_in_words': amount_in_words,
        'class_name': assigned_class_name,
        'assigned_class_name': assigned_class_name,
        'year_sem': year_sem_display,
        'year_sem_display': year_sem_display,
        'raw_year_sem': year_sem,
        'course_name': course_name,
        'academic_year_name': academic_year_name,
        'is_cancelled': is_cancelled,
        'payment_date': first_payment.payment_date,
        'payment_mode': first_payment.get_payment_mode_display(),
        'reference_no': first_payment.reference_no,
    }
    return render(request, 'institute/print_receipt.html', context)


def clean_id_param(val):
    if not val or val in ['None', 'null', 'undefined', '']:
        return None
    return val


@login_required
def fee_reports(request):
    return due_report(request)


@login_required
def daily_fee_collection(request):
    institute = get_current_institute(request)
    
    academic_year_id = clean_id_param(request.GET.get('academic_year_id'))
    course_id = clean_id_param(request.GET.get('course_id'))
    class_id = clean_id_param(request.GET.get('class_id'))
    class_year_id = clean_id_param(request.GET.get('class_year_id'))
    fee_category_id = clean_id_param(request.GET.get('fee_category_id'))
    fee_type_id = clean_id_param(request.GET.get('fee_type_id'))
    date_from = request.GET.get('date_from', '')
    date_to = request.GET.get('date_to', '')
    status_filter = request.GET.get('status', 'active')
    search_query = request.GET.get('q', '').strip()
    
    payments_qs = StudentFeePayment.objects.filter(
        admission__application__institute=institute
    ).select_related(
        'admission', 'admission__application', 'admission__application__student',
        'admission__selected_course', 'admission__assigned_class', 'admission__assigned_class_year',
        'fee_head', 'fee_head__fee_type'
    ).order_by('-created_at', '-id')
    
    if academic_year_id:
        payments_qs = payments_qs.filter(admission__application__academic_year_id=academic_year_id)
    if course_id:
        payments_qs = payments_qs.filter(admission__selected_course_id=course_id)
    if class_id:
        payments_qs = payments_qs.filter(admission__assigned_class_id=class_id)
    if class_year_id:
        payments_qs = payments_qs.filter(admission__assigned_class_year_id=class_year_id)
    if fee_category_id:
        payments_qs = payments_qs.filter(admission__assigned_fee_category_id=fee_category_id)
    if fee_type_id:
        payments_qs = payments_qs.filter(fee_head__fee_type_id=fee_type_id)
    if status_filter == 'active':
        payments_qs = payments_qs.filter(is_cancelled=False)
    elif status_filter == 'cancelled':
        payments_qs = payments_qs.filter(is_cancelled=True)
    if date_from:
        payments_qs = payments_qs.filter(payment_date__gte=date_from)
    if date_to:
        payments_qs = payments_qs.filter(payment_date__lte=date_to)
    if search_query:
        search_filter = (
            Q(receipt_number__icontains=search_query) |
            Q(admission__registration_id__icontains=search_query) |
            Q(admission__register_number__icontains=search_query) |
            Q(admission__application__student__first_name__icontains=search_query) |
            Q(admission__application__student__last_name__icontains=search_query) |
            Q(reference_no__icontains=search_query)
        )
        clean_q = search_query.upper().replace('APP-', '').strip()
        if clean_q.isdigit():
            search_filter |= Q(admission__application__id=int(clean_q)) | Q(admission__id=int(clean_q))
        payments_qs = payments_qs.filter(search_filter)
        
    grouped = group_payments_by_receipt(payments_qs)
    
    total_overall_amount = sum(float(r['grand_total']) for r in grouped if not r.get('is_cancelled'))
    total_overall_discount = sum(float(r.get('discount_amount', 0.0)) for r in grouped if not r.get('is_cancelled'))
    
    paginator = Paginator(grouped, 20)
    page_number = request.GET.get('page', 1)
    page_obj = paginator.get_page(page_number)
    
    total_page_amount = sum(float(r['grand_total']) for r in page_obj.object_list if not r.get('is_cancelled'))
    
    batches = AcademicYear.objects.filter(institute=institute, is_active=True).order_by('-name')
    courses = Course.objects.filter(institute=institute).order_by('name')
    classes = Class.objects.filter(institute=institute).order_by('name')
    class_years = ClassYear.objects.filter(class_obj__institute=institute, is_active=True).order_by('name')
    if class_id:
        class_years = class_years.filter(class_obj_id=class_id)
    fee_categories = FeeCategoryMaster.objects.filter(is_active=True)
    fee_types = FeeType.objects.filter(is_active=True)
    
    return render(request, 'institute/daily_fee_collection.html', {
        'page_obj': page_obj,
        'receipts': page_obj.object_list,
        'total_overall_amount': total_overall_amount,
        'total_overall_discount': total_overall_discount,
        'total_page_amount': total_page_amount,
        'batches': batches,
        'courses': courses,
        'classes': classes,
        'class_years': class_years,
        'fee_categories': fee_categories,
        'fee_types': fee_types,
        'selected_year': academic_year_id,
        'selected_course': course_id,
        'selected_class': class_id,
        'selected_class_year': class_year_id,
        'selected_fee_category': fee_category_id,
        'selected_fee_type': fee_type_id,
        'status_filter': status_filter,
        'date_from': date_from,
        'date_to': date_to,
        'search_query': search_query,
        'active_tab': 'daily_collection'
    })


def _get_effective_fee_assignment(adm, target_ay):
    """
    Returns (eff_class, eff_class_year, eff_fee_category, eff_custom_discount)
    prioritizing StudentAcademicYearFee for `target_ay` and falling back to Admission defaults.
    """
    from academics.models import StudentAcademicYearFee
    ay_fee = None
    if target_ay:
        ay_fee = StudentAcademicYearFee.objects.filter(
            admission=adm,
            academic_year=target_ay
        ).select_related('assigned_class', 'assigned_class_year', 'assigned_fee_category').first()

    if ay_fee:
        eff_cy = ay_fee.assigned_class_year or adm.assigned_class_year
        eff_fc = ay_fee.assigned_fee_category or adm.assigned_fee_category
        eff_disc = ay_fee.custom_discount_percentage if ay_fee.custom_discount_percentage is not None else adm.custom_discount_percentage
        eff_cls = ay_fee.assigned_class or (eff_cy.class_obj if eff_cy else adm.assigned_class)
        return eff_cls, eff_cy, eff_fc, eff_disc

    eff_cy = adm.assigned_class_year
    eff_fc = adm.assigned_fee_category
    eff_disc = adm.custom_discount_percentage
    eff_cls = adm.assigned_class or (eff_cy.class_obj if eff_cy else None)
    return eff_cls, eff_cy, eff_fc, eff_disc


@login_required
def due_report(request):
    institute = get_current_institute(request)
    
    academic_year_id = clean_id_param(request.GET.get('academic_year_id'))
    course_id = clean_id_param(request.GET.get('course_id'))
    class_id = clean_id_param(request.GET.get('class_id'))
    class_year_id = clean_id_param(request.GET.get('class_year_id'))
    fee_category_id = clean_id_param(request.GET.get('fee_category_id'))
    fee_type_id = clean_id_param(request.GET.get('fee_type_id'))
    due_view_mode = request.GET.get('due_view_mode', 'due').strip().lower() or 'due'
    
    # Support both date_from/date_to and due_date_from/due_date_to
    today_date = datetime.date.today()
    today_str = today_date.strftime('%Y-%m-%d')
    due_date_from = request.GET.get('due_date_from', '').strip() or request.GET.get('date_from', '').strip()
    due_date_to = request.GET.get('due_date_to', '').strip() or request.GET.get('date_to', '').strip()
    if request.GET.get('till_today') in ['1', 'true', 'True'] or due_date_to == 'today':
        due_date_to = today_str
    search_query = request.GET.get('q', '').strip()
    student_status = request.GET.get('student_status', 'active').strip().lower()
    
    admissions_qs = Admission.objects.filter(application__institute=institute)
    if student_status and student_status != 'all' and student_status in ['active', 'warned', 'suspended', 'trashed']:
        admissions_qs = admissions_qs.filter(status=student_status)
    if academic_year_id:
        admissions_qs = admissions_qs.filter(application__academic_year_id=academic_year_id)
    if course_id:
        admissions_qs = admissions_qs.filter(selected_course_id=course_id)
    if class_id:
        admissions_qs = admissions_qs.filter(
            Q(assigned_class_id=class_id) | Q(academic_year_fees__assigned_class_id=class_id)
        )
    if class_year_id:
        admissions_qs = admissions_qs.filter(
            Q(assigned_class_year_id=class_year_id) | Q(academic_year_fees__assigned_class_year_id=class_year_id)
        )
    if fee_category_id:
        admissions_qs = admissions_qs.filter(
            Q(assigned_fee_category_id=fee_category_id) | Q(academic_year_fees__assigned_fee_category_id=fee_category_id)
        )
    if search_query:
        search_filter = (
            Q(registration_id__icontains=search_query) |
            Q(register_number__icontains=search_query) |
            Q(application__student__first_name__icontains=search_query) |
            Q(application__student__last_name__icontains=search_query)
        )
        clean_q = search_query.upper().replace('APP-', '').strip()
        if clean_q.isdigit():
            search_filter |= Q(application__id=int(clean_q)) | Q(id=int(clean_q))
        admissions_qs = admissions_qs.filter(search_filter)
        
    admissions = list(admissions_qs.distinct().select_related('application__student', 'application__academic_year', 'selected_course', 'assigned_class', 'assigned_class_year', 'assigned_fee_category'))
    
    batches = AcademicYear.objects.filter(institute=institute).order_by('-name')
    latest_academic_year = AcademicYear.objects.filter(institute=institute, is_active=True).order_by('-name').first() or batches.first()
    selected_ay_obj = AcademicYear.objects.filter(id=academic_year_id, institute=institute).first() if academic_year_id else None
    is_previous_year = bool(academic_year_id and latest_academic_year and int(academic_year_id) != latest_academic_year.id)
    
    roster_data = []
    total_all_demand = 0.0
    total_all_collected = 0.0
    total_all_pending = 0.0
    total_all_refunded = 0.0
    total_all_discount = 0.0
    total_all_prev_dues = 0.0
    
    for adm in admissions:
        target_ay = selected_ay_obj or adm.application.academic_year
        active_class, eff_class_year, eff_fee_category, eff_custom_disc = _get_effective_fee_assignment(adm, target_ay)

        # Re-verify filters against effective year assignment
        if class_id and (not active_class or str(active_class.id) != str(class_id)):
            continue
        if class_year_id and (not eff_class_year or str(eff_class_year.id) != str(class_year_id)):
            continue
        if fee_category_id and (not eff_fee_category or str(eff_fee_category.id) != str(fee_category_id)):
            continue

        if active_class and eff_class_year and eff_fee_category:
            structure = FeeStructure.objects.filter(
                academic_year=target_ay,
                institute=institute,
                course=adm.selected_course,
                class_obj=active_class,
                class_year=eff_class_year,
                fee_category=eff_fee_category
            ).first()
            
            if structure:
                heads = structure.heads.filter(is_active=True)
                if fee_type_id:
                    heads = heads.filter(fee_type_id=fee_type_id)
                if due_date_from:
                    heads = heads.filter(due_date__gte=due_date_from)
                if due_date_to:
                    heads = heads.filter(due_date__lte=due_date_to)
                if due_view_mode == 'overdue':
                    heads = heads.filter(due_date__lt=today_date)
                    
                std_demand = 0.0
                std_collected = 0.0
                std_fines = 0.0
                std_discount = 0.0
                std_manual_discount = 0.0
                discount_pct = 0
                
                heads_list = list(heads)
                has_matching_heads = len(heads_list) > 0
                if not has_matching_heads and (due_date_from or due_date_to or fee_type_id or due_view_mode == 'overdue'):
                    continue
                
                matched_head_ids = []
                for head in heads_list:
                    matched_head_ids.append(head.id)
                    if head.fee_type.name == "Previous Year Dues / Arrears":
                        rollover_records = StudentFeePayment.objects.filter(
                            admission=adm,
                            fee_head=head,
                            reference_no='ROLLOVER-DEMAND',
                            is_cancelled=False
                        )
                        arrear_demand = 0.0
                        for r in rollover_records:
                            if r.remarks and '[Transferred Due: ' in r.remarks:
                                try:
                                    arrear_demand += float(r.remarks.split('[Transferred Due: ')[1].split(']')[0])
                                except Exception:
                                    pass
                        discounted_amount = arrear_demand
                        discount_pct = 0
                        payments = StudentFeePayment.objects.filter(admission=adm, fee_head=head, is_cancelled=False).exclude(reference_no='ROLLOVER-DEMAND')
                        if arrear_demand <= 0.01 and not payments.exists():
                            continue
                    else:
                        if head.fee_type.is_discountable:
                            discount_pct = eff_custom_disc if eff_custom_disc is not None else eff_fee_category.discount_percentage
                            discount_pct = discount_pct or 0
                        else:
                            discount_pct = 0
                            
                        base_amt = float(head.amount)
                        discounted_amount = base_amt * (1 - float(discount_pct) / 100)
                        std_discount += (base_amt - discounted_amount)
                        payments = StudentFeePayment.objects.filter(admission=adm, fee_head=head, is_cancelled=False).exclude(reference_no='ROLLOVER-DEMAND')

                    head_paid = sum(float(p.amount_paid) for p in payments)
                    head_fines = sum(float(p.fine_paid) for p in payments)
                    
                    head_man_disc = 0.0
                    for p in payments:
                        if p.remarks and '[Discount: ' in p.remarks:
                            try:
                                head_man_disc += float(p.remarks.split('[Discount: ')[1].split(']')[0])
                            except Exception:
                                pass
                    std_manual_discount += head_man_disc
                    std_discount += head_man_disc
                    
                    effective_head_demand = max(0.0, discounted_amount - head_man_disc)
                    std_demand += effective_head_demand
                    std_collected += head_paid
                    std_fines += head_fines

                # Also include payments made under a previous fee category in the same academic year & class year
                other_cat_payments = StudentFeePayment.objects.filter(
                    admission=adm,
                    is_cancelled=False,
                    fee_head__fee_structure__academic_year=target_ay,
                    fee_head__fee_structure__class_year=eff_class_year,
                ).exclude(reference_no='ROLLOVER-DEMAND').exclude(fee_head_id__in=matched_head_ids)
                if fee_type_id:
                    other_cat_payments = other_cat_payments.filter(fee_head__fee_type_id=fee_type_id)
                if due_date_from:
                    other_cat_payments = other_cat_payments.filter(fee_head__due_date__gte=due_date_from)
                if due_date_to:
                    other_cat_payments = other_cat_payments.filter(fee_head__due_date__lte=due_date_to)
                if due_view_mode == 'overdue':
                    other_cat_payments = other_cat_payments.filter(fee_head__due_date__lt=today_date)
                for p in other_cat_payments:
                    std_collected += float(p.amount_paid)
                    std_fines += float(p.fine_paid)
                    if p.remarks and '[Discount: ' in p.remarks:
                        try:
                            o_disc = float(p.remarks.split('[Discount: ')[1].split(']')[0])
                            std_manual_discount += o_disc
                            std_discount += o_disc
                            std_demand = max(0.0, std_demand - o_disc)
                        except Exception:
                            pass
                    
                # Approved refunds for this student
                approved_refunds = FeeRefundRequest.objects.filter(admission=adm, status='approved')
                std_refunded = sum(float(r.amount) for r in approved_refunds)
                
                # Demand is not reduced by refunds; refund reduces net collections and restores due
                effective_demand = std_demand
                net_collected = max(0.0, (std_collected + std_fines) - std_refunded)
                pending_fee = max(0.0, effective_demand - max(0.0, std_collected - std_refunded))
                
                # Previous Year Dues
                prev_due_total, _ = get_student_previous_year_dues(adm, target_ay, institute)
                
                if due_view_mode == 'overdue' and pending_fee <= 0.01:
                    continue
                if due_view_mode == 'has_prev_due' and prev_due_total <= 0.01:
                    continue
                if due_view_mode == 'current_due_only' and pending_fee <= 0.01:
                    continue
                    
                roster_data.append({
                    'admission': adm,
                    'effective_class': active_class,
                    'effective_class_year': eff_class_year,
                    'fee_category': eff_fee_category,
                    'discount_pct': discount_pct,
                    'discount_amount': std_discount,
                    'manual_discount': std_manual_discount,
                    'demand': effective_demand,
                    'collected': std_collected + std_fines,
                    'fine_collected': std_fines,
                    'refunded': std_refunded,
                    'net_collected': net_collected,
                    'pending': pending_fee,
                    'previous_due': prev_due_total,
                    'total_overall_due': pending_fee + prev_due_total,
                    'current_year_due': get_student_current_year_due(adm, latest_academic_year, institute) if is_previous_year else 0.0,
                })
                
                total_all_demand += effective_demand
                total_all_collected += net_collected
                total_all_pending += pending_fee
                total_all_refunded += std_refunded
                total_all_discount += std_discount
                total_all_prev_dues += prev_due_total

    paginator = Paginator(roster_data, 25)
    page_number = request.GET.get('page', 1)
    page_obj = paginator.get_page(page_number)

    batches = AcademicYear.objects.filter(institute=institute, is_active=True).order_by('-name')
    courses = Course.objects.filter(institute=institute).order_by('name')
    classes = Class.objects.filter(institute=institute).order_by('name')
    class_years = ClassYear.objects.filter(class_obj__institute=institute, is_active=True).order_by('name')
    if class_id:
        class_years = class_years.filter(class_obj_id=class_id)
    fee_categories = FeeCategoryMaster.objects.filter(is_active=True)
    fee_types = FeeType.objects.filter(is_active=True)
    
    return render(request, 'institute/due_report.html', {
        'page_obj': page_obj,
        'roster_data': page_obj.object_list,
        'total_all_demand': total_all_demand,
        'total_all_collected': total_all_collected,
        'total_all_pending': total_all_pending,
        'total_all_refunded': total_all_refunded,
        'total_all_discount': total_all_discount,
        'total_all_prev_dues': total_all_prev_dues,
        'batches': batches,
        'latest_academic_year': latest_academic_year,
        'is_previous_year': is_previous_year,
        'courses': courses,
        'classes': classes,
        'class_years': class_years,
        'fee_categories': fee_categories,
        'fee_types': fee_types,
        'selected_year': academic_year_id,
        'selected_course': course_id,
        'selected_class': class_id,
        'selected_class_year': class_year_id,
        'selected_fee_category': fee_category_id,
        'selected_status': student_status,
        'selected_due_view_mode': due_view_mode,
        'due_date_from': due_date_from,
        'due_date_to': due_date_to,
        'date_from': due_date_from,
        'date_to': due_date_to,
        'search_query': search_query,
        'today_date': today_str,
        'active_tab': 'due_report'
    })


@login_required
def transferred_fees_report(request):
    institute = get_current_institute(request)
    from academics.models import TransferredFee
    
    source_year_id = clean_id_param(request.GET.get('source_year_id'))
    target_year_id = clean_id_param(request.GET.get('target_year_id'))
    date_from = request.GET.get('date_from', '')
    date_to = request.GET.get('date_to', '')
    search_query = request.GET.get('q', '').strip()
    
    qs = TransferredFee.objects.filter(institute=institute).select_related(
        'admission', 'admission__application', 'admission__application__student',
        'admission__selected_course', 'admission__assigned_class', 'admission__assigned_class_year',
        'source_academic_year', 'target_academic_year', 'transferred_by'
    ).order_by('-created_at')
    
    if source_year_id:
        qs = qs.filter(source_academic_year_id=source_year_id)
    if target_year_id:
        qs = qs.filter(target_academic_year_id=target_year_id)
    if date_from:
        qs = qs.filter(created_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(created_at__date__lte=date_to)
    if search_query:
        qs = qs.filter(
            Q(admission__application__student__first_name__icontains=search_query) |
            Q(admission__application__student__last_name__icontains=search_query) |
            Q(admission__registration_id__icontains=search_query) |
            Q(admission__register_number__icontains=search_query) |
            Q(discount_reason__icontains=search_query) |
            Q(remarks__icontains=search_query)
        )
        
    total_count = qs.count()
    total_original = sum(float(t.original_due_amount) for t in qs)
    total_discount = sum(float(t.discount_amount) for t in qs)
    total_net_transferred = sum(float(t.transferred_amount) for t in qs)
    
    paginator = Paginator(qs, 25)
    page_number = request.GET.get('page', 1)
    page_obj = paginator.get_page(page_number)
    
    batches = AcademicYear.objects.filter(institute=institute).order_by('-name')
    
    return render(request, 'institute/transferred_fees_report.html', {
        'page_obj': page_obj,
        'transfers': page_obj.object_list,
        'total_count': total_count,
        'total_original': total_original,
        'total_discount': total_discount,
        'total_net_transferred': total_net_transferred,
        'batches': batches,
        'selected_source_year': source_year_id,
        'selected_target_year': target_year_id,
        'date_from': date_from,
        'date_to': date_to,
        'search_query': search_query,
        'active_tab': 'transferred_fees'
    })


@login_required
def export_transferred_fees_excel(request):
    institute = get_current_institute(request)
    from academics.models import TransferredFee
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    
    source_year_id = clean_id_param(request.GET.get('source_year_id'))
    target_year_id = clean_id_param(request.GET.get('target_year_id'))
    date_from = request.GET.get('date_from', '')
    date_to = request.GET.get('date_to', '')
    search_query = request.GET.get('q', '').strip()
    
    qs = TransferredFee.objects.filter(institute=institute).select_related(
        'admission', 'admission__application', 'admission__application__student',
        'admission__selected_course', 'admission__assigned_class', 'admission__assigned_class_year',
        'source_academic_year', 'target_academic_year', 'transferred_by'
    ).order_by('-created_at')
    
    if source_year_id:
        qs = qs.filter(source_academic_year_id=source_year_id)
    if target_year_id:
        qs = qs.filter(target_academic_year_id=target_year_id)
    if date_from:
        qs = qs.filter(created_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(created_at__date__lte=date_to)
    if search_query:
        qs = qs.filter(
            Q(admission__application__student__first_name__icontains=search_query) |
            Q(admission__application__student__last_name__icontains=search_query) |
            Q(admission__registration_id__icontains=search_query) |
            Q(discount_reason__icontains=search_query)
        )
        
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Transferred Fees"
    
    headers = [
        "Transfer ID", "Date", "Student Name", "Reg / Admission #",
        "Course", "Class", "From Academic Year", "To Academic Year",
        "Original Due (₹)", "Discount Concession (₹)", "Discount Reason",
        "Net Transferred Arrears (₹)", "Status", "Transferred By"
    ]
    ws.append(headers)
    
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
    
    for col_num in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_num)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
        
    for item in qs:
        app = item.admission.application
        ws.append([
            f"TRF-{item.id:05d}",
            item.created_at.strftime('%Y-%m-%d %H:%M'),
            app.display_name,
            item.admission.registration_id or item.admission.register_number or str(item.admission.id),
            item.admission.selected_course.name if item.admission.selected_course else "--",
            item.admission.assigned_class.name if item.admission.assigned_class else "--",
            item.source_academic_year.name if item.source_academic_year else "--",
            item.target_academic_year.name if item.target_academic_year else "--",
            float(item.original_due_amount),
            float(item.discount_amount),
            item.discount_reason or "--",
            float(item.transferred_amount),
            item.status.upper(),
            item.transferred_by.get_full_name() or item.transferred_by.username if item.transferred_by else "Admin"
        ])
        
    for col in ws.columns:
        max_len = max(len(str(cell.value or '')) for cell in col)
        col_letter = get_column_letter(col[0].column)
        ws.column_dimensions[col_letter].width = max(max_len + 3, 12)
        
    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="transferred_fees_report_{datetime.date.today()}.xlsx"'
    wb.save(response)
    return response


@login_required
def reports_center(request):
    institute = get_current_institute(request)
    from academics.models import TransferredFee
    
    total_students_count = Admission.objects.filter(application__institute=institute, status='active').count()
    total_receipts_count = StudentFeePayment.objects.filter(admission__application__institute=institute, is_cancelled=False).exclude(reference_no='ROLLOVER-DEMAND').values('receipt_number').distinct().count()
    total_transfers_count = TransferredFee.objects.filter(institute=institute).count()
    total_refunds_count = FeeRefundRequest.objects.filter(institute=institute).count()
    
    return render(request, 'institute/reports_center.html', {
        'total_students_count': total_students_count,
        'total_receipts_count': total_receipts_count,
        'total_transfers_count': total_transfers_count,
        'total_refunds_count': total_refunds_count,
        'active_tab': 'reports_center'
    })


@login_required
def fee_refund_request(request):
    institute = get_current_institute(request)
    
    classes = Class.objects.filter(institute=institute).order_by('name')
    courses = Course.objects.filter(institute=institute).order_by('name')
    
    selected_class_id = clean_id_param(request.GET.get('class_id'))
    search_query = request.GET.get('q', '').strip()
    selected_admission_id = clean_id_param(request.GET.get('admission_id'))
    
    # POST ACTION: Submit Refund Request with Itemized Fee Type Splits
    if request.method == 'POST':
        adm_id = request.POST.get('admission_id')
        reason = request.POST.get('reason', '').strip()
        
        target_admission = get_object_or_404(Admission, id=adm_id, application__institute=institute)
        active_payments = StudentFeePayment.objects.filter(admission=target_admission, is_cancelled=False)
        
        # Parse manual splits: fee_type_amount_<fee_type_id>
        split_items = []
        total_split_amount = 0.0
        has_validation_error = False

        for key, val in request.POST.items():
            if key.startswith('fee_type_amount_'):
                ft_id = key.replace('fee_type_amount_', '')
                val_str = val.strip()
                if val_str:
                    try:
                        amt = float(val_str)
                    except ValueError:
                        amt = 0.0
                        
                    if amt > 0:
                        ft_obj = FeeType.objects.filter(id=ft_id).first()
                        if ft_obj:
                            # Validate against max_refundable for this specific fee_type
                            ft_payments = active_payments.filter(fee_head__fee_type=ft_obj)
                            ft_paid = sum(float(p.amount_paid) + float(p.fine_paid) for p in ft_payments)
                            ft_refunded = sum(float(item.amount) for item in FeeRefundRequestItem.objects.filter(
                                refund_request__admission=target_admission,
                                refund_request__status='approved',
                                fee_type=ft_obj
                            ))
                            ft_pending = sum(float(item.amount) for item in FeeRefundRequestItem.objects.filter(
                                refund_request__admission=target_admission,
                                refund_request__status='pending',
                                fee_type=ft_obj
                            ))
                            ft_max = max(0.0, ft_paid - (ft_refunded + ft_pending))
                            
                            if amt > ft_max + 0.01:  # small floating point margin
                                messages.error(request, f"Validation Failed: Refund amount ₹{amt:.2f} for {ft_obj.name} exceeds eligible paid balance of ₹{ft_max:.2f}.")
                                has_validation_error = True
                            else:
                                split_items.append({'fee_type': ft_obj, 'amount': amt})
                                total_split_amount += amt

        # Fallback if submitted without fee_type_amount_ inputs
        if not split_items and not has_validation_error:
            amount_raw = request.POST.get('amount', '').strip()
            try:
                single_amt = float(amount_raw)
            except ValueError:
                single_amt = 0.0
                
            if single_amt > 0:
                main_ft = FeeType.objects.filter(name__icontains='Tuition').first() or FeeType.objects.first()
                if main_ft:
                    split_items.append({'fee_type': main_ft, 'amount': single_amt})
                    total_split_amount = single_amt

        if not has_validation_error:
            if total_split_amount <= 0:
                messages.error(request, "Please enter a valid refund amount (greater than ₹0.00) for at least one fee type.")
            elif not reason:
                messages.error(request, "Please enter a valid reason for submitting this refund request.")
            else:
                refund_obj = FeeRefundRequest.objects.create(
                    institute=institute,
                    admission=target_admission,
                    amount=total_split_amount,
                    reason=reason,
                    status='pending',
                    requested_by=request.user
                )
                for item in split_items:
                    FeeRefundRequestItem.objects.create(
                        refund_request=refund_obj,
                        fee_type=item['fee_type'],
                        amount=item['amount']
                    )
                from .models import log_activity
                log_activity(
                    user=request.user,
                    module="Fee Management",
                    activity=f"Requested Fee Refund #{refund_obj.id} of ₹{total_split_amount:.2f} for student {target_admission.application.display_name} ({target_admission.registration_id or target_admission.id})",
                    institute=institute
                )
                messages.success(request, f"Refund request of ₹{total_split_amount:.2f} for {target_admission.application.display_name} submitted successfully! Status set to Pending Approval.")
                return redirect(f"{request.path}?admission_id={target_admission.id}")

    # Search & Listing admissions
    admissions_qs = Admission.objects.filter(application__institute=institute)
    if selected_class_id:
        admissions_qs = admissions_qs.filter(assigned_class_id=selected_class_id)
    if search_query:
        search_filter = (
            Q(registration_id__icontains=search_query) |
            Q(register_number__icontains=search_query) |
            Q(application__student__first_name__icontains=search_query) |
            Q(application__student__last_name__icontains=search_query) |
            Q(application__student__username__icontains=search_query)
        )
        if search_query.isdigit():
            search_filter |= Q(application__id=int(search_query)) | Q(id=int(search_query))
        admissions_qs = admissions_qs.filter(search_filter)
        
    students_list = list(admissions_qs.select_related(
        'application__student', 'selected_course', 'assigned_class', 'assigned_class_year', 'assigned_fee_category'
    )[:50])
    
    selected_student_details = None
    if selected_admission_id:
        selected_admission = Admission.objects.filter(id=selected_admission_id, application__institute=institute).select_related(
            'application__student', 'selected_course', 'assigned_class', 'assigned_class_year', 'assigned_fee_category'
        ).first()
        
        if selected_admission:
            active_payments = StudentFeePayment.objects.filter(admission=selected_admission, is_cancelled=False).select_related('fee_head__fee_type')
            total_paid = sum(float(p.amount_paid) for p in active_payments)
            total_fines = sum(float(p.fine_paid) for p in active_payments)
            
            refunds_qs = FeeRefundRequest.objects.filter(admission=selected_admission).prefetch_related('items__fee_type')
            approved_refunds = refunds_qs.filter(status='approved')
            pending_refunds = refunds_qs.filter(status='pending')
            
            total_refunded = sum(float(r.amount) for r in approved_refunds)
            total_pending = sum(float(r.amount) for r in pending_refunds)
            
            # Parse collection discounts granted to student
            total_discount = 0.0
            for p in active_payments:
                if p.remarks and '[Discount: ' in p.remarks:
                    try:
                        total_discount += float(p.remarks.split('[Discount: ')[1].split(']')[0])
                    except Exception:
                        pass
            if total_discount == 0.0 and selected_admission.discount_amount:
                total_discount = float(selected_admission.discount_amount)

            max_refundable = max(0.0, (total_paid + total_fines) - (total_refunded + total_pending))
            
            # Build Itemized Fee Type Breakdown for Student
            fee_type_breakdown = []
            tagged_fee_types = set()
            
            active_class = selected_admission.assigned_class or (selected_admission.assigned_class_year.class_obj if selected_admission.assigned_class_year else None)
            structure = None
            if active_class and selected_admission.assigned_class_year and selected_admission.assigned_fee_category:
                structure = FeeStructure.objects.filter(
                    academic_year=selected_admission.application.academic_year,
                    institute=institute,
                    course=selected_admission.selected_course,
                    class_obj=active_class,
                    class_year=selected_admission.assigned_class_year,
                    fee_category=selected_admission.assigned_fee_category
                ).first()
                if structure:
                    for h in structure.heads.filter(is_active=True):
                        tagged_fee_types.add(h.fee_type)

            for p in active_payments:
                if p.fee_head and p.fee_head.fee_type:
                    tagged_fee_types.add(p.fee_head.fee_type)
                    
            if not tagged_fee_types:
                tagged_fee_types = set(FeeType.objects.filter(is_active=True))

            std_demand = 0.0
            if structure:
                for head in structure.heads.filter(is_active=True):
                    pct = selected_admission.custom_discount_percentage if selected_admission.custom_discount_percentage is not None else selected_admission.assigned_fee_category.discount_percentage
                    pct = pct or 0 if head.fee_type.is_discountable else 0
                    std_demand += float(head.amount) * (1 - float(pct) / 100)

            for ft in sorted(tagged_fee_types, key=lambda x: x.name):
                ft_payments = active_payments.filter(fee_head__fee_type=ft)
                ft_paid = sum(float(p.amount_paid) + float(p.fine_paid) for p in ft_payments)
                ft_discount = 0.0
                for p in ft_payments:
                    if p.remarks and '[Discount: ' in p.remarks:
                        try:
                            ft_discount += float(p.remarks.split('[Discount: ')[1].split(']')[0])
                        except Exception:
                            pass
                
                ft_refunded = sum(float(item.amount) for item in FeeRefundRequestItem.objects.filter(
                    refund_request__admission=selected_admission,
                    refund_request__status='approved',
                    fee_type=ft
                ))
                
                ft_pending = sum(float(item.amount) for item in FeeRefundRequestItem.objects.filter(
                    refund_request__admission=selected_admission,
                    refund_request__status='pending',
                    fee_type=ft
                ))
                
                ft_max = max(0.0, ft_paid - (ft_refunded + ft_pending))
                
                fee_type_breakdown.append({
                    'fee_type': ft,
                    'paid_amount': ft_paid,
                    'discount_amount': ft_discount,
                    'refunded_amount': ft_refunded,
                    'pending_refund_amount': ft_pending,
                    'max_refundable': ft_max
                })

            net_due = max(0.0, std_demand - total_discount - ((total_paid + total_fines) - total_refunded))

            selected_student_details = {
                'admission': selected_admission,
                'total_demand': std_demand,
                'total_discount': total_discount,
                'total_paid': total_paid,
                'total_fines': total_fines,
                'total_paid_gross': total_paid + total_fines,
                'total_refunded': total_refunded,
                'total_pending': total_pending,
                'max_refundable': max_refundable,
                'net_due': net_due,
                'fee_type_breakdown': fee_type_breakdown,
                'refund_history': refunds_qs.order_by('-requested_at')
            }

    return render(request, 'institute/fee_refund_request.html', {
        'classes': classes,
        'courses': courses,
        'selected_class_id': selected_class_id,
        'search_query': search_query,
        'students_list': students_list,
        'selected_student_details': selected_student_details,
        'active_tab': 'refund_request'
    })


@login_required
def fee_refund_approval(request):
    institute = get_current_institute(request)
    
    fee_categories = FeeCategoryMaster.objects.filter(is_active=True)
    classes = Class.objects.filter(institute=institute).order_by('name')
    
    status_filter = request.GET.get('status', 'all')
    selected_category = clean_id_param(request.GET.get('fee_category_id'))
    selected_class = clean_id_param(request.GET.get('class_id'))
    search_query = request.GET.get('q', '').strip()
    date_from = request.GET.get('date_from', '')
    date_to = request.GET.get('date_to', '')
    
    refund_qs = FeeRefundRequest.objects.filter(institute=institute).select_related(
        'admission', 'admission__application', 'admission__application__student',
        'admission__selected_course', 'admission__assigned_class', 'admission__assigned_fee_category',
        'requested_by', 'approved_by', 'cancelled_by'
    ).order_by('-requested_at')
    
    if status_filter in ['pending', 'approved', 'cancelled']:
        refund_qs = refund_qs.filter(status=status_filter)
    if selected_category:
        refund_qs = refund_qs.filter(admission__assigned_fee_category_id=selected_category)
    if selected_class:
        refund_qs = refund_qs.filter(admission__assigned_class_id=selected_class)
    if date_from:
        refund_qs = refund_qs.filter(requested_at__date__gte=date_from)
    if date_to:
        refund_qs = refund_qs.filter(requested_at__date__lte=date_to)
    if search_query:
        search_filter = (
            Q(admission__registration_id__icontains=search_query) |
            Q(admission__register_number__icontains=search_query) |
            Q(admission__application__student__first_name__icontains=search_query) |
            Q(admission__application__student__last_name__icontains=search_query) |
            Q(admission__application__student__username__icontains=search_query) |
            Q(receipt_number__icontains=search_query) |
            Q(reason__icontains=search_query)
        )
        if search_query.isdigit():
            search_filter |= Q(admission__application__id=int(search_query)) | Q(admission__id=int(search_query))
        refund_qs = refund_qs.filter(search_filter)

    all_refunds = FeeRefundRequest.objects.filter(institute=institute)
    total_count = all_refunds.count()
    pending_qs = all_refunds.filter(status='pending')
    pending_count = pending_qs.count()
    pending_amount = sum(float(r.amount) for r in pending_qs)
    
    approved_qs = all_refunds.filter(status='approved')
    approved_count = approved_qs.count()
    approved_amount = sum(float(r.amount) for r in approved_qs)
    
    cancelled_count = all_refunds.filter(status='cancelled').count()

    paginator = Paginator(refund_qs, 20)
    page_number = request.GET.get('page', 1)
    page_obj = paginator.get_page(page_number)

    return render(request, 'institute/fee_refund_approval.html', {
        'page_obj': page_obj,
        'refund_requests': page_obj.object_list,
        'total_count': total_count,
        'pending_count': pending_count,
        'pending_amount': pending_amount,
        'approved_count': approved_count,
        'approved_amount': approved_amount,
        'cancelled_count': cancelled_count,
        'fee_categories': fee_categories,
        'classes': classes,
        'status_filter': status_filter,
        'selected_category': selected_category,
        'selected_class': selected_class,
        'search_query': search_query,
        'date_from': date_from,
        'date_to': date_to,
        'active_tab': 'refund_approval'
    })


@login_required
def fee_refund_approve(request, refund_id):
    institute = get_current_institute(request)
    from django.utils import timezone
    from .models import log_activity
    
    refund_req = get_object_or_404(FeeRefundRequest, id=refund_id, institute=institute)
    if refund_req.status != 'pending':
        messages.warning(request, f"Refund Request #{refund_req.id} is already processed as '{refund_req.get_status_display()}'.")
        return redirect('fee_refund_approval')
        
    receipt_no = f"RFND-{refund_req.id:05d}"
    refund_req.status = 'approved'
    refund_req.approved_by = request.user
    refund_req.approved_at = timezone.now()
    refund_req.receipt_number = receipt_no
    refund_req.save()
    
    log_activity(
        user=request.user,
        module="Fee Management",
        activity=f"Approved Fee Refund Request #{refund_req.id} (Ref: {receipt_no}) of ₹{refund_req.amount:.2f} for student {refund_req.admission.application.display_name}",
        institute=institute
    )
    
    messages.success(request, f"Fee Refund Request #{refund_req.id} for ₹{refund_req.amount:.2f} APPROVED successfully (Refund Voucher #{receipt_no}).")
    return redirect('fee_refund_approval')


@login_required
def fee_refund_cancel(request, refund_id):
    institute = get_current_institute(request)
    from django.utils import timezone
    from .models import log_activity
    
    refund_req = get_object_or_404(FeeRefundRequest, id=refund_id, institute=institute)
    if refund_req.status != 'pending':
        messages.warning(request, f"Refund Request #{refund_req.id} is already processed as '{refund_req.get_status_display()}'.")
        return redirect('fee_refund_approval')
        
    reason = request.POST.get('cancellation_reason', 'Cancelled by administrator').strip()
    refund_req.status = 'cancelled'
    refund_req.cancellation_reason = reason
    refund_req.cancelled_by = request.user
    refund_req.cancelled_at = timezone.now()
    refund_req.save()
    
    log_activity(
        user=request.user,
        module="Fee Management",
        activity=f"Cancelled/Rejected Fee Refund Request #{refund_req.id} for student {refund_req.admission.application.display_name}. Reason: {reason}",
        institute=institute
    )
    
    messages.info(request, f"Fee Refund Request #{refund_req.id} for ₹{refund_req.amount:.2f} has been CANCELLED/REJECTED.")
    return redirect('fee_refund_approval')


@login_required
def collect_multiple_fees(request, admission_id):
    admission = get_object_or_404(Admission, id=admission_id, application__institute=get_current_institute(request))
    
    if request.method == 'POST':
        head_ids = request.POST.getlist('head_ids')
        payment_mode = request.POST.get('payment_mode', 'cash')
        reference_no = request.POST.get('reference_no', '')
        remarks = request.POST.get('remarks', '')
        payment_date_str = request.POST.get('payment_date', '').strip()
        manual_rcpt_no = request.POST.get('manual_receipt_no', '').strip()
        discount_amount = request.POST.get('discount_amount', 0)
        discount_reason = request.POST.get('discount_reason', '').strip()
        
        if not head_ids:
            messages.error(request, "No fee heads were selected for collection.")
            return redirect('manage_student_fees', admission_id=admission_id)
            
        success_count = 0
        total_collected = 0.0
        
        try:
            active_class = admission.assigned_class or (admission.assigned_class_year.class_obj if admission.assigned_class_year else None)
            disc_val = float(discount_amount) if discount_amount else 0.0
            
            if payment_date_str:
                try:
                    p_date = datetime.datetime.strptime(payment_date_str, '%Y-%m-%d').date()
                except Exception:
                    p_date = datetime.date.today()
            else:
                p_date = datetime.date.today()
                
            heads = FeeHead.objects.filter(id__in=head_ids, is_active=True).select_related('fee_structure__academic_year', 'fee_structure__fee_category', 'fee_type')
            if heads.exists():
                inst = admission.application.institute if admission.application else (admission.selected_course.institute if admission.selected_course else get_current_institute(request))
                if manual_rcpt_no:
                    existing_pay = find_duplicate_institute_receipt(inst, manual_rcpt_no)
                    if existing_pay:
                        existing_name = existing_pay.admission.application.display_name if existing_pay.admission and existing_pay.admission.application else "another student"
                        existing_reg = existing_pay.admission.registration_id if existing_pay.admission else ""
                        messages.error(
                            request,
                            f"Duplicate Receipt Number: '#{manual_rcpt_no}' is already used in {inst.name} (Student: {existing_name}{f' - ID: {existing_reg}' if existing_reg else ''}). Please enter a unique receipt number."
                        )
                        redirect_url = reverse('manage_student_fees', args=[admission_id])
                        first_h = heads.first()
                        if first_h and first_h.fee_structure and first_h.fee_structure.academic_year:
                            redirect_url += f"?academic_year_id={first_h.fee_structure.academic_year.id}"
                        elif request.POST.get('academic_year_id') or request.GET.get('academic_year_id'):
                            ay_id = request.POST.get('academic_year_id') or request.GET.get('academic_year_id')
                            redirect_url += f"?academic_year_id={ay_id}"
                        return redirect(redirect_url)
                rcpt_no = manual_rcpt_no if manual_rcpt_no else generate_receipt_number(inst)
                
                if disc_val > 0 or discount_reason:
                    if disc_val > 0:
                        remarks = f"{remarks} [Discount: {disc_val:.2f}]".strip()
                        admission.discount_amount = float(admission.discount_amount or 0.0) + disc_val
                    if discount_reason:
                        admission.discount_reason = discount_reason
                    admission.save()
                
                from academics.models import StudentAcademicYearFee
                for head in heads:
                    fs = head.fee_structure
                    ay = fs.academic_year if fs else None
                    ay_fee = StudentAcademicYearFee.objects.filter(admission=admission, academic_year=ay).first() if ay else None
                    custom_disc = ay_fee.custom_discount_percentage if (ay_fee and ay_fee.custom_discount_percentage is not None) else admission.custom_discount_percentage
                    cat_obj = ay_fee.assigned_fee_category if ay_fee else (fs.fee_category if fs else admission.assigned_fee_category)
                    
                    if head.fee_type.name == "Previous Year Dues / Arrears":
                        rollover_records = StudentFeePayment.objects.filter(
                            admission=admission,
                            fee_head=head,
                            reference_no='ROLLOVER-DEMAND',
                            is_cancelled=False
                        )
                        arrear_demand = 0.0
                        for r in rollover_records:
                            if r.remarks and '[Transferred Due: ' in r.remarks:
                                try:
                                    arrear_demand += float(r.remarks.split('[Transferred Due: ')[1].split(']')[0])
                                except Exception:
                                    pass
                        discounted_amount = arrear_demand
                        discount_pct = 0
                        has_fine = False
                        fine_amt = 0.0
                        payments = StudentFeePayment.objects.filter(admission=admission, fee_head=head, is_cancelled=False).exclude(reference_no='ROLLOVER-DEMAND')
                    else:
                        if head.fee_type.is_discountable:
                            discount_pct = custom_disc if custom_disc is not None else (cat_obj.discount_percentage if cat_obj else 0)
                            discount_pct = discount_pct or 0
                        else:
                            discount_pct = 0
                            
                        discounted_amount = float(head.amount) * (1 - float(discount_pct) / 100)
                        
                        has_fine = False
                        fine_amt = 0.0
                        if datetime.date.today() > head.due_date:
                            has_fine = True
                            fine_amt = float(head.fine_amount)
                            
                        payments = StudentFeePayment.objects.filter(admission=admission, fee_head=head, is_cancelled=False).exclude(reference_no='ROLLOVER-DEMAND')
                    
                    paid_fee = sum(float(p.amount_paid) for p in payments)
                    paid_fine = sum(float(p.fine_paid) for p in payments)
                    
                    # Approved refunds for this specific FeeType
                    approved_head_refunds = sum(float(item.amount) for item in FeeRefundRequestItem.objects.filter(
                        refund_request__admission=admission,
                        refund_request__status='approved',
                        fee_type=head.fee_type
                    ))
                    net_paid_fee = max(0.0, paid_fee - approved_head_refunds)
                    
                    head_discount = 0.0
                    for p in payments:
                        if p.remarks and '[Discount: ' in p.remarks:
                            try:
                                head_discount += float(p.remarks.split('[Discount: ')[1].split(']')[0])
                            except Exception:
                                pass
                    
                    effective_demand = max(0.0, discounted_amount - head_discount)
                    pending_fee = max(0.0, effective_demand - net_paid_fee)
                    pending_fine = max(0.0, fine_amt - paid_fine) if has_fine else 0.0
                    
                    # Check if overdue fine penalty was checked or unchecked
                    include_fine_str = request.POST.get(f'include_fine_{head.id}', '1')
                    take_fine = (include_fine_str != '0')
                    effective_pending_fine = pending_fine if take_fine else 0.0
                    max_head_due = pending_fee + effective_pending_fine
                    
                    if pending_fee > 0 or effective_pending_fine > 0:
                        # Support Partial option for Bulk collection from editable head amount inputs
                        custom_amt_str = request.POST.get(f'head_amount_{head.id}')
                        if custom_amt_str is not None and str(custom_amt_str).strip() != '':
                            try:
                                head_target_amt = float(custom_amt_str)
                            except ValueError:
                                head_target_amt = max_head_due
                        else:
                            head_target_amt = max_head_due
                            
                        head_target_amt = max(0.0, min(head_target_amt, max_head_due))
                        
                        if head_target_amt > 0:
                            fine_val = min(effective_pending_fine, head_target_amt)
                            amt_val = min(pending_fee, head_target_amt - fine_val)
                            
                            StudentFeePayment.objects.create(
                                admission=admission,
                                fee_head=head,
                                amount_paid=amt_val,
                                fine_paid=fine_val,
                                discount_amount=disc_val if success_count == 0 else 0.0,
                                discount_reason=discount_reason or (admission.discount_reason if disc_val > 0 else ""),
                                payment_mode=payment_mode,
                                reference_no=reference_no,
                                receipt_number=rcpt_no,
                                remarks=remarks,
                                payment_date=p_date
                            )
                            total_collected += (amt_val + fine_val)
                            success_count += 1
                            
                    if success_count > 0:
                        from .models import log_activity
                        log_activity(
                            user=request.user,
                            module="Fee Management",
                            activity=f"Bulk collected ₹{total_collected:.2f} across {success_count} heads for student {admission.application.display_name} (Receipt #{rcpt_no})",
                            institute=admission.application.institute
                        )
                        messages.success(request, f"Successfully collected ₹{total_collected:.2f} across {success_count} fee head(s)! Receipt #{rcpt_no}")
                    else:
                        messages.warning(request, "Selected fee heads were already fully settled.")
        except Exception as e:
            messages.error(request, f"Error processing bulk collection: {str(e)}")
            
    redirect_url = reverse('manage_student_fees', args=[admission_id])
    first_h = heads.first() if 'heads' in locals() and heads.exists() else None
    if first_h and first_h.fee_structure and first_h.fee_structure.academic_year:
        redirect_url += f"?academic_year_id={first_h.fee_structure.academic_year.id}"
        if first_h.fee_structure.class_year_id:
            redirect_url += f"&class_year_id={first_h.fee_structure.class_year_id}"
        if first_h.fee_structure.fee_category_id:
            redirect_url += f"&fee_category_id={first_h.fee_structure.fee_category_id}"
    elif request.POST.get('academic_year_id') or request.GET.get('academic_year_id'):
        ay_id = request.POST.get('academic_year_id') or request.GET.get('academic_year_id')
        redirect_url += f"?academic_year_id={ay_id}"
    return redirect(redirect_url)


# =========================
# SYSTEM BACKUP & RESTORE
# =========================
from io import BytesIO
from django.contrib.admin.views.decorators import staff_member_required
from .backup import generate_zip_backup

@staff_member_required
def system_backup_view(request):
    """
    Renders the backup dashboard template where staff can request a backup.
    """
    return render(request, 'institute/backup.html')

@staff_member_required
def download_backup_view(request):
    """
    Generates and streams a zip file backup.
    """
    try:
        buffer = BytesIO()
        generate_zip_backup(buffer)
        buffer.seek(0)
        
        response = HttpResponse(buffer.getvalue(), content_type='application/zip')
        filename = f"jdt_backup_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
        response['Content-Disposition'] = f'attachment; filename={filename}'
        
        from .models import log_activity
        log_activity(
            user=request.user,
            module="System Backup",
            activity=f"Downloaded system ZIP backup: {filename}",
            institute=None
        )
        return response
    except Exception as e:
        messages.error(request, f"Failed to generate backup: {str(e)}")
        return redirect('system_backup')


# =============================================================================
# EXPORT FEE REPORTS AND AUDITS
# =============================================================================
@login_required
def export_fee_reports_excel(request):
    institute = get_current_institute(request)
    report_type = request.GET.get('report_type', 'entire')
    
    academic_year_id = clean_id_param(request.GET.get('academic_year_id'))
    course_id = clean_id_param(request.GET.get('course_id'))
    class_id = clean_id_param(request.GET.get('class_id'))
    class_year_id = clean_id_param(request.GET.get('class_year_id'))
    fee_category_id = clean_id_param(request.GET.get('fee_category_id'))
    fee_type_id = clean_id_param(request.GET.get('fee_type_id'))
    due_view_mode = request.GET.get('due_view_mode', 'due').strip().lower() or 'due'
    
    # Support both date_from/date_to and due_date_from/due_date_to
    today_date = datetime.date.today()
    due_date_from = request.GET.get('due_date_from', '').strip() or request.GET.get('date_from', '').strip()
    due_date_to = request.GET.get('due_date_to', '').strip() or request.GET.get('date_to', '').strip()
    if request.GET.get('till_today') in ['1', 'true', 'True'] or due_date_to == 'today':
        due_date_to = today_date.strftime('%Y-%m-%d')
    date_from = request.GET.get('date_from', '').strip()
    date_to = request.GET.get('date_to', '').strip()
    search_query = request.GET.get('q', '').strip()
    student_status = request.GET.get('student_status', 'active').strip().lower()
    
    # Filter admissions (Roster)
    admissions_qs = Admission.objects.filter(application__institute=institute)
    if student_status and student_status != 'all' and student_status in ['active', 'warned', 'suspended', 'trashed']:
        admissions_qs = admissions_qs.filter(status=student_status)
    if academic_year_id:
        admissions_qs = admissions_qs.filter(application__academic_year_id=academic_year_id)
    if course_id:
        admissions_qs = admissions_qs.filter(selected_course_id=course_id)
    if class_id:
        admissions_qs = admissions_qs.filter(
            Q(assigned_class_id=class_id) | Q(academic_year_fees__assigned_class_id=class_id)
        )
    if class_year_id:
        admissions_qs = admissions_qs.filter(
            Q(assigned_class_year_id=class_year_id) | Q(academic_year_fees__assigned_class_year_id=class_year_id)
        )
    if fee_category_id:
        admissions_qs = admissions_qs.filter(
            Q(assigned_fee_category_id=fee_category_id) | Q(academic_year_fees__assigned_fee_category_id=fee_category_id)
        )
    if search_query:
        search_filter = (
            Q(registration_id__icontains=search_query) |
            Q(register_number__icontains=search_query) |
            Q(application__student__first_name__icontains=search_query) |
            Q(application__student__last_name__icontains=search_query)
        )
        clean_q = search_query.upper().replace('APP-', '').strip()
        if clean_q.isdigit():
            search_filter |= Q(application__id=int(clean_q)) | Q(id=int(clean_q))
        admissions_qs = admissions_qs.filter(search_filter)
        
    admissions = admissions_qs.distinct().select_related('application__student', 'application__academic_year', 'assigned_class', 'assigned_class_year', 'assigned_fee_category')
    selected_ay_obj = AcademicYear.objects.filter(id=academic_year_id, institute=institute).first() if academic_year_id else None
    
    # Filter payments (Audit Log)
    ledger_payments = StudentFeePayment.objects.filter(admission__application__institute=institute).select_related('admission__application__student', 'fee_head__fee_type').order_by('-created_at')
    if fee_type_id:
        ledger_payments = ledger_payments.filter(fee_head__fee_type_id=fee_type_id)
    if fee_category_id:
        ledger_payments = ledger_payments.filter(admission__assigned_fee_category_id=fee_category_id)
    audit_date_from = date_from or due_date_from
    audit_date_to = date_to or due_date_to
    if audit_date_from:
        ledger_payments = ledger_payments.filter(payment_date__gte=audit_date_from)
    if audit_date_to:
        ledger_payments = ledger_payments.filter(payment_date__lte=audit_date_to)

    wb = Workbook()
    ws = wb.active
    
    if report_type == 'audit':
        ws.title = "Collection Audit Log"
        headers = ['Receipt ID', 'Date', 'Candidate Name', 'Register No', 'Demanded Heads', 'Amount Paid', 'Discount Concession', 'Reason of Discount', 'Penalty Paid', 'Mode', 'Reference No']
        ws.append(headers)
        
        grouped_audit = group_payments_by_receipt(ledger_payments)
        for p in grouped_audit:
            ws.append([
                f"#{p['receipt_number']}",
                p['payment_date'].strftime('%Y-%m-%d') if p['payment_date'] else '-',
                p['admission'].application.display_name,
                p['admission'].registration_id or '-',
                p['fee_types_str'],
                float(p['total_amount_paid']),
                float(p.get('discount_amount', 0.0)),
                p.get('discount_reason') or '-',
                float(p['total_fine_paid']),
                p['payment_mode_display'],
                p['reference_no'] or '-'
            ])
            
    else:
        # Entire Fee Report or Outstanding Balance Roster
        if report_type == 'roster':
            ws.title = "Outstanding Balance Roster"
        else:
            ws.title = "Entire Fee Report"
            
        headers = ['Register No', 'Student Name', 'Term & Class', 'Fee Category', 'Net Demand', 'Discount Concession', 'Reason of Discount', 'Gross Paid', 'Approved Refunds', 'Net Collected', 'Pending Balance', 'Past Year Dues']
        ws.append(headers)
        
        for adm in admissions:
            target_ay = selected_ay_obj or adm.application.academic_year
            active_class, eff_class_year, eff_fee_category, eff_custom_disc = _get_effective_fee_assignment(adm, target_ay)
            if class_id and (not active_class or str(active_class.id) != str(class_id)):
                continue
            if class_year_id and (not eff_class_year or str(eff_class_year.id) != str(class_year_id)):
                continue
            if fee_category_id and (not eff_fee_category or str(eff_fee_category.id) != str(fee_category_id)):
                continue
            if active_class and eff_class_year and eff_fee_category:
                structure = FeeStructure.objects.filter(
                    academic_year=target_ay,
                    institute=institute,
                    course=adm.selected_course,
                    class_obj=active_class,
                    class_year=eff_class_year,
                    fee_category=eff_fee_category
                ).first()
                
                if structure:
                    heads = structure.heads.filter(is_active=True)
                    if fee_type_id:
                        heads = heads.filter(fee_type_id=fee_type_id)
                    if due_date_from:
                        heads = heads.filter(due_date__gte=due_date_from)
                    if due_date_to:
                        heads = heads.filter(due_date__lte=due_date_to)
                    if due_view_mode == 'overdue':
                        heads = heads.filter(due_date__lt=today_date)
                        
                    heads_list = list(heads)
                    has_matching_heads = len(heads_list) > 0
                    if not has_matching_heads and (due_date_from or due_date_to or fee_type_id or due_view_mode == 'overdue'):
                        continue
                        
                    std_demand = 0.0
                    std_collected = 0.0
                    std_fines = 0.0
                    std_discount = 0.0
                    matched_head_ids = []
                    
                    for head in heads_list:
                        matched_head_ids.append(head.id)
                        if head.fee_type.name == "Previous Year Dues / Arrears":
                            rollover_records = StudentFeePayment.objects.filter(
                                admission=adm,
                                fee_head=head,
                                reference_no='ROLLOVER-DEMAND',
                                is_cancelled=False
                            )
                            arrear_demand = 0.0
                            for r in rollover_records:
                                if r.remarks and '[Transferred Due: ' in r.remarks:
                                    try:
                                        arrear_demand += float(r.remarks.split('[Transferred Due: ')[1].split(']')[0])
                                    except Exception:
                                        pass
                            discounted_amount = arrear_demand
                            discount_pct = 0
                            payments = StudentFeePayment.objects.filter(admission=adm, fee_head=head, is_cancelled=False).exclude(reference_no='ROLLOVER-DEMAND')
                            if arrear_demand <= 0.01 and not payments.exists():
                                continue
                        else:
                            if head.fee_type.is_discountable:
                                discount_pct = eff_custom_disc if eff_custom_disc is not None else eff_fee_category.discount_percentage
                                discount_pct = discount_pct or 0
                            else:
                                discount_pct = 0
                                
                            base_amt = float(head.amount)
                            discounted_amount = base_amt * (1 - float(discount_pct) / 100)
                            std_discount += (base_amt - discounted_amount)
                            payments = StudentFeePayment.objects.filter(admission=adm, fee_head=head, is_cancelled=False).exclude(reference_no='ROLLOVER-DEMAND')
                            
                        head_paid = sum(float(p.amount_paid) for p in payments)
                        head_fines = sum(float(p.fine_paid) for p in payments)
                        head_man_disc = 0.0
                        for p in payments:
                            if p.remarks and '[Discount: ' in p.remarks:
                                try:
                                    head_man_disc += float(p.remarks.split('[Discount: ')[1].split(']')[0])
                                except Exception:
                                    pass
                        std_discount += head_man_disc
                        effective_head_demand = max(0.0, discounted_amount - head_man_disc)
                        std_demand += effective_head_demand
                        std_collected += head_paid
                        std_fines += head_fines

                    other_cat_payments = StudentFeePayment.objects.filter(
                        admission=adm,
                        is_cancelled=False,
                        fee_head__fee_structure__academic_year=target_ay,
                        fee_head__fee_structure__class_year=eff_class_year,
                    ).exclude(reference_no='ROLLOVER-DEMAND').exclude(fee_head_id__in=matched_head_ids)
                    if fee_type_id:
                        other_cat_payments = other_cat_payments.filter(fee_head__fee_type_id=fee_type_id)
                    if due_date_from:
                        other_cat_payments = other_cat_payments.filter(fee_head__due_date__gte=due_date_from)
                    if due_date_to:
                        other_cat_payments = other_cat_payments.filter(fee_head__due_date__lte=due_date_to)
                    if due_view_mode == 'overdue':
                        other_cat_payments = other_cat_payments.filter(fee_head__due_date__lt=today_date)
                    for p in other_cat_payments:
                        std_collected += float(p.amount_paid)
                        std_fines += float(p.fine_paid)
                        if p.remarks and '[Discount: ' in p.remarks:
                            try:
                                o_disc = float(p.remarks.split('[Discount: ')[1].split(']')[0])
                                std_discount += o_disc
                                std_demand = max(0.0, std_demand - o_disc)
                            except Exception:
                                pass
                    
                    # Approved refunds for this student
                    approved_refunds = FeeRefundRequest.objects.filter(admission=adm, status='approved')
                    std_refunded = sum(float(r.amount) for r in approved_refunds)
                    
                    effective_demand = std_demand
                    gross_paid = std_collected + std_fines
                    net_collected = max(0.0, gross_paid - std_refunded)
                    pending_fee = max(0.0, effective_demand - max(0.0, std_collected - std_refunded))
                    prev_due_total, _ = get_student_previous_year_dues(adm, target_ay, institute)
                    
                    if due_view_mode == 'overdue' and pending_fee <= 0.01:
                        continue
                    if due_view_mode == 'has_prev_due' and prev_due_total <= 0.01:
                        continue
                    if due_view_mode == 'current_due_only' and pending_fee <= 0.01:
                        continue
                    if report_type == 'roster' and (pending_fee <= 0 and prev_due_total <= 0):
                        continue # Skip fully paid students for outstanding roster
                        
                    class_term_str = f"{eff_class_year.name} - {active_class.name}" if active_class else (eff_class_year.name if eff_class_year else '-')
                    ws.append([
                        adm.registration_id or '-',
                        adm.application.display_name,
                        class_term_str,
                        eff_fee_category.name if eff_fee_category else '-',
                        std_demand,
                        std_discount,
                        adm.discount_reason or '-',
                        gross_paid,
                        std_refunded,
                        net_collected,
                        pending_fee,
                        prev_due_total
                    ])
                    
    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="Fee_Report_{report_type}_{datetime.datetime.now().strftime("%Y%m%d")}.xlsx"'
    wb.save(response)
    return response


@login_required
def export_fee_reports_pdf(request):
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    
    institute = get_current_institute(request)
    report_type = request.GET.get('report_type', 'entire')
    
    academic_year_id = clean_id_param(request.GET.get('academic_year_id'))
    course_id = clean_id_param(request.GET.get('course_id'))
    class_id = clean_id_param(request.GET.get('class_id'))
    class_year_id = clean_id_param(request.GET.get('class_year_id'))
    fee_category_id = clean_id_param(request.GET.get('fee_category_id'))
    fee_type_id = clean_id_param(request.GET.get('fee_type_id'))
    due_view_mode = request.GET.get('due_view_mode', 'due').strip().lower() or 'due'
    today_date = datetime.date.today()
    due_date_from = request.GET.get('due_date_from', '').strip() or request.GET.get('date_from', '').strip()
    due_date_to = request.GET.get('due_date_to', '').strip() or request.GET.get('date_to', '').strip()
    if request.GET.get('till_today') in ['1', 'true', 'True'] or due_date_to == 'today':
        due_date_to = today_date.strftime('%Y-%m-%d')
    date_from = request.GET.get('date_from', '').strip()
    date_to = request.GET.get('date_to', '').strip()
    search_query = request.GET.get('q', '').strip()
    student_status = request.GET.get('student_status', 'active').strip().lower()
    
    # Filter admissions (Roster)
    admissions_qs = Admission.objects.filter(application__institute=institute)
    if student_status and student_status != 'all' and student_status in ['active', 'warned', 'suspended', 'trashed']:
        admissions_qs = admissions_qs.filter(status=student_status)
    if academic_year_id:
        admissions_qs = admissions_qs.filter(application__academic_year_id=academic_year_id)
    if course_id:
        admissions_qs = admissions_qs.filter(selected_course_id=course_id)
    if class_id:
        admissions_qs = admissions_qs.filter(
            Q(assigned_class_id=class_id) | Q(academic_year_fees__assigned_class_id=class_id)
        )
    if class_year_id:
        admissions_qs = admissions_qs.filter(
            Q(assigned_class_year_id=class_year_id) | Q(academic_year_fees__assigned_class_year_id=class_year_id)
        )
    if fee_category_id:
        admissions_qs = admissions_qs.filter(
            Q(assigned_fee_category_id=fee_category_id) | Q(academic_year_fees__assigned_fee_category_id=fee_category_id)
        )
    if search_query:
        search_filter = (
            Q(registration_id__icontains=search_query) |
            Q(register_number__icontains=search_query) |
            Q(application__student__first_name__icontains=search_query) |
            Q(application__student__last_name__icontains=search_query)
        )
        clean_q = search_query.upper().replace('APP-', '').strip()
        if clean_q.isdigit():
            search_filter |= Q(application__id=int(clean_q)) | Q(id=int(clean_q))
        admissions_qs = admissions_qs.filter(search_filter)
        
    admissions = list(admissions_qs.distinct().select_related('application__student', 'application__academic_year', 'assigned_class', 'assigned_class_year', 'assigned_fee_category'))
    selected_ay_obj = AcademicYear.objects.filter(id=academic_year_id, institute=institute).first() if academic_year_id else None
    
    # Filter payments (Audit Log)
    ledger_payments = StudentFeePayment.objects.filter(admission__application__institute=institute).select_related('admission__application__student', 'fee_head__fee_type').order_by('-created_at')
    if fee_type_id:
        ledger_payments = ledger_payments.filter(fee_head__fee_type_id=fee_type_id)
    if fee_category_id:
        ledger_payments = ledger_payments.filter(admission__assigned_fee_category_id=fee_category_id)
    audit_date_from = date_from or due_date_from
    audit_date_to = date_to or due_date_to
    if audit_date_from:
        ledger_payments = ledger_payments.filter(payment_date__gte=audit_date_from)
    if audit_date_to:
        ledger_payments = ledger_payments.filter(payment_date__lte=audit_date_to)

    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=landscape(A4), rightMargin=30, leftMargin=30, topMargin=30, bottomMargin=30)
    elements = []
    
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle('ReportTitle', parent=styles['Normal'], fontSize=16, fontName='Helvetica-Bold', leading=20, alignment=1, spaceAfter=15)
    header_style = ParagraphStyle('TableHeader', parent=styles['Normal'], fontSize=9, fontName='Helvetica-Bold', textColor=colors.whitesmoke)
    cell_style = ParagraphStyle('TableCell', parent=styles['Normal'], fontSize=8, fontName='Helvetica', leading=10)
    
    # Add Title
    title_text = "ENTIRE FEE REPORT"
    if report_type == 'roster':
        title_text = "OUTSTANDING BALANCE ROSTER"
    elif report_type == 'audit':
        title_text = "DAILY COLLECTION AUDIT LOG"
        
    elements.append(Paragraph(f"{institute.name.upper()}<br/><font size='12'>{title_text}</font>", title_style))
    elements.append(Spacer(1, 10))
    
    if report_type == 'audit':
        headers = [
            Paragraph("Receipt ID", header_style),
            Paragraph("Date", header_style),
            Paragraph("Candidate Name", header_style),
            Paragraph("Register No", header_style),
            Paragraph("Demanded Heads", header_style),
            Paragraph("Amount Paid", header_style),
            Paragraph("Discount", header_style),
            Paragraph("Penalty Paid", header_style),
            Paragraph("Mode", header_style),
            Paragraph("Reference No", header_style)
        ]
        
        data = [headers]
        grouped_audit = group_payments_by_receipt(ledger_payments)
        for p in grouped_audit:
            data.append([
                Paragraph(f"#{p['receipt_number']}", cell_style),
                Paragraph(p['payment_date'].strftime('%Y-%m-%d') if p['payment_date'] else '-', cell_style),
                Paragraph(p['admission'].application.display_name, cell_style),
                Paragraph(p['admission'].registration_id or '-', cell_style),
                Paragraph(p['fee_types_str'], cell_style),
                Paragraph(f"₹{p['total_amount_paid']:.2f}", cell_style),
                Paragraph(f"₹{p.get('discount_amount', 0.0):.2f}", cell_style),
                Paragraph(f"₹{p['total_fine_paid']:.2f}", cell_style),
                Paragraph(p['payment_mode_display'], cell_style),
                Paragraph(p['reference_no'] or '-', cell_style)
            ])
            
        t = Table(data, colWidths=[55, 60, 110, 70, 95, 65, 55, 65, 60, 85])
    else:
        headers = [
            Paragraph("Register No", header_style),
            Paragraph("Student Name", header_style),
            Paragraph("Term & Class", header_style),
            Paragraph("Fee Category", header_style),
            Paragraph("Net Demand", header_style),
            Paragraph("Discount", header_style),
            Paragraph("Paid Fees", header_style),
            Paragraph("Fines", header_style),
            Paragraph("Pending Balance", header_style),
            Paragraph("Past Dues", header_style)
        ]
        
        data = [headers]
        for adm in admissions:
            target_ay = selected_ay_obj or adm.application.academic_year
            active_class, eff_class_year, eff_fee_category, eff_custom_disc = _get_effective_fee_assignment(adm, target_ay)
            if class_id and (not active_class or str(active_class.id) != str(class_id)):
                continue
            if class_year_id and (not eff_class_year or str(eff_class_year.id) != str(class_year_id)):
                continue
            if fee_category_id and (not eff_fee_category or str(eff_fee_category.id) != str(fee_category_id)):
                continue
            if active_class and eff_class_year and eff_fee_category:
                structure = FeeStructure.objects.filter(
                    academic_year=target_ay,
                    institute=institute,
                    course=adm.selected_course,
                    class_obj=active_class,
                    class_year=eff_class_year,
                    fee_category=eff_fee_category
                ).first()
                
                if structure:
                    heads = structure.heads.filter(is_active=True)
                    if fee_type_id:
                        heads = heads.filter(fee_type_id=fee_type_id)
                    if due_date_from:
                        heads = heads.filter(due_date__gte=due_date_from)
                    if due_date_to:
                        heads = heads.filter(due_date__lte=due_date_to)
                    if due_view_mode == 'overdue':
                        heads = heads.filter(due_date__lt=today_date)
                        
                    heads_list = list(heads)
                    has_matching_heads = len(heads_list) > 0
                    if not has_matching_heads and (due_date_from or due_date_to or fee_type_id or due_view_mode == 'overdue'):
                        continue

                    std_demand = 0.0
                    std_collected = 0.0
                    std_fines = 0.0
                    std_discount = 0.0
                    matched_head_ids = []
                    
                    for head in heads_list:
                        matched_head_ids.append(head.id)
                        if head.fee_type.name == "Previous Year Dues / Arrears":
                            rollover_records = StudentFeePayment.objects.filter(
                                admission=adm,
                                fee_head=head,
                                reference_no='ROLLOVER-DEMAND',
                                is_cancelled=False
                            )
                            arrear_demand = 0.0
                            for r in rollover_records:
                                if r.remarks and '[Transferred Due: ' in r.remarks:
                                    try:
                                        arrear_demand += float(r.remarks.split('[Transferred Due: ')[1].split(']')[0])
                                    except Exception:
                                        pass
                            discounted_amount = arrear_demand
                            discount_pct = 0
                            payments = StudentFeePayment.objects.filter(admission=adm, fee_head=head, is_cancelled=False).exclude(reference_no='ROLLOVER-DEMAND')
                            if arrear_demand <= 0.01 and not payments.exists():
                                continue
                        else:
                            if head.fee_type.is_discountable:
                                discount_pct = eff_custom_disc if eff_custom_disc is not None else eff_fee_category.discount_percentage
                                discount_pct = discount_pct or 0
                            else:
                                discount_pct = 0
                                
                            base_amt = float(head.amount)
                            discounted_amount = base_amt * (1 - float(discount_pct) / 100)
                            std_discount += (base_amt - discounted_amount)
                            payments = StudentFeePayment.objects.filter(admission=adm, fee_head=head, is_cancelled=False).exclude(reference_no='ROLLOVER-DEMAND')
                            
                        head_paid = sum(float(p.amount_paid) for p in payments)
                        head_fines = sum(float(p.fine_paid) for p in payments)
                        head_man_disc = 0.0
                        for p in payments:
                            if p.remarks and '[Discount: ' in p.remarks:
                                try:
                                    head_man_disc += float(p.remarks.split('[Discount: ')[1].split(']')[0])
                                except Exception:
                                    pass
                        std_discount += head_man_disc
                        effective_head_demand = max(0.0, discounted_amount - head_man_disc)
                        std_demand += effective_head_demand
                        std_collected += head_paid
                        std_fines += head_fines

                    other_cat_payments = StudentFeePayment.objects.filter(
                        admission=adm,
                        is_cancelled=False,
                        fee_head__fee_structure__academic_year=target_ay,
                        fee_head__fee_structure__class_year=eff_class_year,
                    ).exclude(reference_no='ROLLOVER-DEMAND').exclude(fee_head_id__in=matched_head_ids)
                    if fee_type_id:
                        other_cat_payments = other_cat_payments.filter(fee_head__fee_type_id=fee_type_id)
                    if due_date_from:
                        other_cat_payments = other_cat_payments.filter(fee_head__due_date__gte=due_date_from)
                    if due_date_to:
                        other_cat_payments = other_cat_payments.filter(fee_head__due_date__lte=due_date_to)
                    if due_view_mode == 'overdue':
                        other_cat_payments = other_cat_payments.filter(fee_head__due_date__lt=today_date)
                    for p in other_cat_payments:
                        std_collected += float(p.amount_paid)
                        std_fines += float(p.fine_paid)
                        if p.remarks and '[Discount: ' in p.remarks:
                            try:
                                o_disc = float(p.remarks.split('[Discount: ')[1].split(']')[0])
                                std_discount += o_disc
                                std_demand = max(0.0, std_demand - o_disc)
                            except Exception:
                                pass
                    
                    # Approved refunds for this student
                    approved_refunds = FeeRefundRequest.objects.filter(admission=adm, status='approved')
                    std_refunded = sum(float(r.amount) for r in approved_refunds)
                    
                    effective_demand = std_demand
                    gross_paid = std_collected + std_fines
                    net_collected = max(0.0, gross_paid - std_refunded)
                    pending_fee = max(0.0, effective_demand - max(0.0, std_collected - std_refunded))
                    prev_due_total, _ = get_student_previous_year_dues(adm, target_ay, institute)
                    
                    if due_view_mode == 'overdue' and pending_fee <= 0.01:
                        continue
                    if due_view_mode == 'has_prev_due' and prev_due_total <= 0.01:
                        continue
                    if due_view_mode == 'current_due_only' and pending_fee <= 0.01:
                        continue
                    if report_type == 'roster' and (pending_fee <= 0 and prev_due_total <= 0):
                        continue
                        
                    class_term_str = f"{eff_class_year.name} - {active_class.name}" if active_class else (eff_class_year.name if eff_class_year else '-')
                    data.append([
                        Paragraph(adm.registration_id or '-', cell_style),
                        Paragraph(adm.application.display_name, cell_style),
                        Paragraph(class_term_str, cell_style),
                        Paragraph(eff_fee_category.name if eff_fee_category else '-', cell_style),
                        Paragraph(f"₹{std_demand:.2f}", cell_style),
                        Paragraph(f"₹{std_discount:.2f}", cell_style),
                        Paragraph(f"₹{gross_paid:.2f}", cell_style),
                        Paragraph(f"₹{std_fines:.2f}", cell_style),
                        Paragraph(f"₹{pending_fee:.2f}", cell_style),
                        Paragraph(f"₹{prev_due_total:.2f}", cell_style)
                    ])
                    
        t = Table(data, colWidths=[65, 120, 110, 85, 55, 50, 55, 50, 65, 65])
        
    t.setStyle(TableStyle([
        ('BACKGROUND', (0,0), (-1,0), colors.HexColor('#1e293b')),
        ('ALIGN', (0,0), (-1,-1), 'LEFT'),
        ('VALIGN', (0,0), (-1,-1), 'MIDDLE'),
        ('GRID', (0,0), (-1,-1), 0.5, colors.HexColor('#e2e8f0')),
        ('PADDING', (0,0), (-1,-1), 6),
    ]))
    elements.append(t)
    
    doc.build(elements)
    response = HttpResponse(buffer.getvalue(), content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="Fee_Report_{report_type}_{datetime.datetime.now().strftime("%Y%m%d")}.pdf"'
    return response


@login_required
def export_payments_pdf(request):
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    
    institute = get_current_institute(request)
    if not institute:
        return HttpResponse("Unauthorized", status=401)
        
    payments = Payment.objects.filter(application__institute=institute).select_related('application__student')
    
    search_query = request.GET.get('q', '')
    date_from = request.GET.get('date_from', '')
    date_to = request.GET.get('date_to', '')
    status_filter = request.GET.get('status', 'all')
    
    if search_query:
        payments = payments.filter(
            Q(application__student__first_name__icontains=search_query) |
            Q(application__student__username__icontains=search_query) |
            Q(gateway_transaction_id__icontains=search_query) |
            Q(application__id__icontains=search_query)
        ).distinct()

    if date_from:
        payments = payments.filter(created_at__date__gte=date_from)
    if date_to:
        payments = payments.filter(created_at__date__lte=date_to)
    if status_filter and status_filter != 'all':
        payments = payments.filter(status=status_filter)

    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=landscape(A4), rightMargin=30, leftMargin=30, topMargin=30, bottomMargin=30)
    elements = []
    
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle('ReportTitle', parent=styles['Normal'], fontSize=16, fontName='Helvetica-Bold', leading=20, alignment=1, spaceAfter=15)
    header_style = ParagraphStyle('TableHeader', parent=styles['Normal'], fontSize=9, fontName='Helvetica-Bold', textColor=colors.whitesmoke)
    cell_style = ParagraphStyle('TableCell', parent=styles['Normal'], fontSize=8, fontName='Helvetica', leading=10)
    
    elements.append(Paragraph(f"{institute.name.upper()}<br/><font size='12'>PAYMENT TRANSACTION REPORT</font>", title_style))
    elements.append(Spacer(1, 10))
    
    headers = [
        Paragraph("Form Number", header_style),
        Paragraph("Student Name", header_style),
        Paragraph("Mobile No.", header_style),
        Paragraph("Payment Status", header_style),
        Paragraph("Amount", header_style),
        Paragraph("Payment Mode", header_style),
        Paragraph("Gateway Transaction ID", header_style),
        Paragraph("Payment Date", header_style)
    ]
    
    data = [headers]
    for p in payments:
        student_name = p.application.display_name
        student_mobile = p.application.student_mobile
        created_at_str = p.payment_date.strftime('%Y-%m-%d') if p.payment_date else (p.created_at.strftime('%Y-%m-%d %H:%M') if p.created_at else '')
        status_display = dict(Payment._meta.get_field('status').choices).get(p.status, p.status).title()
        
        data.append([
            Paragraph(f"#{p.application.id}", cell_style),
            Paragraph(student_name, cell_style),
            Paragraph(student_mobile or '-', cell_style),
            Paragraph(status_display, cell_style),
            Paragraph(f"₹{p.amount:.2f}", cell_style),
            Paragraph(p.payment_mode or '-', cell_style),
            Paragraph(p.gateway_transaction_id or '-', cell_style),
            Paragraph(created_at_str, cell_style)
        ])
        
    t = Table(data, colWidths=[50, 140, 90, 80, 70, 70, 130, 110])
    t.setStyle(TableStyle([
        ('BACKGROUND', (0,0), (-1,0), colors.HexColor('#1e293b')),
        ('ALIGN', (0,0), (-1,-1), 'LEFT'),
        ('VALIGN', (0,0), (-1,-1), 'MIDDLE'),
        ('GRID', (0,0), (-1,-1), 0.5, colors.HexColor('#e2e8f0')),
        ('PADDING', (0,0), (-1,-1), 6),
    ]))
    elements.append(t)
    
    doc.build(elements)
    response = HttpResponse(buffer.getvalue(), content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="Payment_Details_{institute.name}.pdf"'
    return response


@login_required
def activity_logs_view(request):
    if request.user.role != 'institute' and not request.user.is_staff and not request.user.is_superuser:
        return redirect('/')
        
    institute = get_current_institute(request)
    if not institute and (request.user.is_staff or request.user.is_superuser):
        institute = Institute.objects.first()

    if not institute:
        messages.error(request, "No Institute context found.")
        return redirect('/')

    selected_user_id = request.GET.get('user_id')
    date_from = request.GET.get('date_from', '')
    date_to = request.GET.get('date_to', '')
    
    from .models import UserActivityLog
    logs_qs = UserActivityLog.objects.filter(institute=institute).select_related('user').order_by('-created_at')
    
    if selected_user_id:
        logs_qs = logs_qs.filter(user_id=selected_user_id)
    if date_from:
        logs_qs = logs_qs.filter(created_at__date__gte=date_from)
    if date_to:
        logs_qs = logs_qs.filter(created_at__date__lte=date_to)
        
    from django.core.paginator import Paginator
    paginator = Paginator(logs_qs, 50)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)
    
    from django.contrib.auth import get_user_model
    User = get_user_model()
    users = User.objects.filter(activity_logs__institute=institute).distinct()
    
    if not users.exists():
        from django.db.models import Q
        users = User.objects.filter(Q(role='institute') | Q(is_staff=True) | Q(is_superuser=True))
        
    return render(request, 'institute/activity_logs.html', {
        'page_obj': page_obj,
        'users': users,
        'selected_user_id': selected_user_id,
        'date_from': date_from,
        'date_to': date_to,
    })


@login_required
def manage_attendance(request):
    institute = get_current_institute(request)
    if not institute:
        messages.error(request, "No Institute context found.")
        return redirect('/')

    from academics.models import Class, StudentAttendance
    classes = Class.objects.filter(institute=institute).select_related('course')
    
    selected_class_id = request.GET.get('class_id')
    selected_date_str = request.GET.get('date', datetime.date.today().strftime('%Y-%m-%d'))
    
    try:
        selected_date = datetime.datetime.strptime(selected_date_str, '%Y-%m-%d').date()
    except Exception:
        selected_date = datetime.date.today()
        selected_date_str = selected_date.strftime('%Y-%m-%d')

    selected_class = None
    admissions = []
    
    if selected_class_id:
        selected_class = Class.objects.filter(id=selected_class_id).first()
        if selected_class:
            admissions = list(Admission.objects.filter(
                Q(assigned_class=selected_class) | Q(assigned_class__isnull=True, selected_course=selected_class.course)
            ).exclude(status='trashed').select_related('application__student'))

    if request.method == 'POST' and selected_class:
        att_date_str = request.POST.get('attendance_date', selected_date_str)
        try:
            att_date = datetime.datetime.strptime(att_date_str, '%Y-%m-%d').date()
        except Exception:
            att_date = datetime.date.today()

        marked_names = []
        for adm in admissions:
            status_val = request.POST.get(f'status_{adm.id}', 'present')
            remarks_val = request.POST.get(f'remarks_{adm.id}', '')
            StudentAttendance.objects.update_or_create(
                admission=adm,
                date=att_date,
                defaults={
                    'status': status_val,
                    'remarks': remarks_val,
                    'marked_by': request.user
                }
            )
            st_name = get_student_name(adm.application) if (adm.application and hasattr(adm.application, 'student')) else (adm.guardian_name or f"Student #{adm.id}")
            marked_names.append(st_name)

        names_str = ", ".join(marked_names) if marked_names else "students"
        messages.success(request, f"You are successfully marked attendance of {names_str} for {selected_class.name} on {att_date}!")
        return redirect(f"{request.path}?class_id={selected_class.id}&date={att_date_str}")

    # Fetch existing attendance logs for the selected date
    existing_att = {}
    if selected_class and selected_date:
        logs = StudentAttendance.objects.filter(
            date=selected_date
        )
        for log in logs:
            existing_att[log.admission_id] = log

    for adm in admissions:
        log = existing_att.get(adm.id)
        adm.current_attendance_status = log.status if log else 'present'
        adm.current_attendance_remarks = log.remarks if log else ''

    return render(request, 'institute/manage_attendance.html', {
        'classes': classes,
        'selected_class': selected_class,
        'selected_class_id': selected_class_id,
        'selected_date_str': selected_date_str,
        'admissions': admissions,
    })


# =========================
# TEACHER STUDENT DOCUMENT MANAGEMENT
# =========================

@login_required
def upload_student_document_by_teacher(request, admission_id):
    """
    Allows institute staff/teachers to upload internal student documents
    (e.g., Student ID Card, Previous Marksheet, Transfer Certificate, etc.)
    Hidden from student portal login.
    """
    if request.user.role != 'institute':
        messages.error(request, "Access denied.")
        return redirect('institute_root')

    admission = get_object_or_404(Admission, id=admission_id, application__institute=get_current_institute(request))
    
    if request.method == 'POST':
        title = request.POST.get('title', '').strip()
        doc_type = request.POST.get('doc_type', 'Other').strip()
        doc_file = request.FILES.get('document_file')

        if not title or not doc_file:
            messages.error(request, "Please provide both document title and file.")
        else:
            doc = StudentDocument.objects.create(
                admission=admission,
                title=title,
                doc_type=doc_type,
                file=doc_file,
                uploaded_by=request.user,
                is_teacher_uploaded=True
            )
            messages.success(request, f"Document '{doc.title}' ({doc.doc_type}) uploaded successfully for {admission.application.display_name}!")

    return redirect(request.META.get('HTTP_REFERER', 'student_list'))


@login_required
def delete_student_document_by_teacher(request, doc_id):
    """
    Allows teachers/staff to delete an uploaded student document.
    """
    if request.user.role != 'institute':
        messages.error(request, "Access denied.")
        return redirect('institute_root')

    doc = get_object_or_404(StudentDocument, id=doc_id, admission__application__institute=request.user.institute)
    title = doc.title
    if doc.file:
        doc.file.delete(save=False)
    doc.delete()
    messages.success(request, f"Document '{title}' deleted successfully.")

    return redirect(request.META.get('HTTP_REFERER', 'student_list'))


# =========================
# HELPER & MULTI-INSTITUTE SWITCHER
# =========================

def get_current_institute(request):
    """
    Helper function to retrieve the active institute for the logged-in user.
    Falls back to request.user.institute if not set.
    """
    if hasattr(request.user, 'get_active_institute'):
        inst = request.user.get_active_institute(request)
        if inst:
            return inst
    return getattr(request.user, 'institute', None)


@login_required
def switch_active_institute(request, institute_id):
    """
    Switches the active institute context for multi-tagged staff/admin users.
    """
    from .models import Institute
    target_inst = get_object_or_404(Institute, id=institute_id)
    accessible = request.user.get_accessible_institutes() if hasattr(request.user, 'get_accessible_institutes') else ([request.user.institute] if getattr(request.user, 'institute', None) else [])

    if request.user.is_superuser or target_inst in accessible:
        request.session['active_institute_id'] = target_inst.id
        messages.success(request, f"Switched active institute to '{target_inst.name}'")
    else:
        messages.error(request, "You do not have access to that institute.")

    referer = request.META.get('HTTP_REFERER', '')
    if referer and any(p in referer for p in ['/student/', '/fees/collect/', '/fees/manage/', '/fees/settle/']):
        return redirect('/institute/dashboard/')

    return redirect(referer if referer else '/institute/dashboard/')


# =========================
# EMPLOYEE PRIVILEGES & MULTI-INSTITUTE TAGGING MANAGEMENT
# =========================

@login_required
def employee_privileges_view(request):
    """
    Admin control panel to tag institutes and set module privileges for staff/teachers.
    """
    if not (request.user.is_superuser or request.user.is_staff or request.user.has_privilege('perm_employee_privileges')):
        messages.error(request, "Access denied. Employee Privileges Management requires administrative rights.")
        return redirect('institute_root')

    from accounts.models import User, UserPrivilege
    from .models import Institute

    # Search & Filter Users (Only staff/institute role users)
    user_search = request.GET.get('user_search', '').strip()

    users_qs = User.objects.filter(Q(role='institute') | Q(is_staff=True) | Q(is_superuser=True)).order_by('username')
    if user_search:
        users_qs = users_qs.filter(
            Q(username__icontains=user_search) |
            Q(first_name__icontains=user_search) |
            Q(last_name__icontains=user_search) |
            Q(email__icontains=user_search)
        )

    selected_user_id = request.GET.get('user_id') or request.POST.get('user_id')
    selected_user = None
    if selected_user_id:
        selected_user = User.objects.filter(id=selected_user_id).first()
    if not selected_user and users_qs.exists():
        selected_user = users_qs.first()

    all_institutes = Institute.objects.all().order_by('name')

    # Fetch or create UserPrivilege object
    user_priv = None
    if selected_user:
        user_priv, _ = UserPrivilege.objects.get_or_create(user=selected_user)

    if request.method == 'POST' and selected_user:
        # 1. Update Primary Default Institute
        default_inst_id = request.POST.get('default_institute')
        if default_inst_id:
            default_inst = Institute.objects.filter(id=default_inst_id).first()
            if default_inst:
                selected_user.institute = default_inst
                selected_user.save()

        # 2. Update Tagged Multi-Institutes
        tagged_inst_ids = request.POST.getlist('tagged_institutes')
        tagged_institutes = Institute.objects.filter(id__in=tagged_inst_ids)
        selected_user.accessible_institutes.set(tagged_institutes)

        # 3. Update Module Privileges
        perm_fields = [
            'perm_admin_dashboard',
            'perm_admissions_overview', 'perm_student_registration', 'perm_student_list', 'perm_rank_list',
            'perm_attendance', 'perm_notices', 'perm_timetables', 'perm_academic_results', 'perm_course_inventory',
            'perm_fee_reports', 'perm_fee_receipts', 'perm_payment_details', 'perm_delete_fee_collection',
            'perm_cancel_fee_receipt',
            'perm_activity_logs', 'perm_system_backup', 'perm_employee_privileges'
        ]

        for p_field in perm_fields:
            setattr(user_priv, p_field, request.POST.get(p_field) == 'on')
        user_priv.save()

        messages.success(request, f"Employee Privileges and Tagged Institutes updated successfully for {selected_user.username}!")
        return redirect(f"{request.path}?user_id={selected_user.id}")

    # Tagged institutes for selected user
    user_tagged_inst_ids = list(selected_user.accessible_institutes.values_list('id', flat=True)) if selected_user else []

    return render(request, 'institute/employee_privileges.html', {
        'users': users_qs,
        'selected_user': selected_user,
        'user_priv': user_priv,
        'all_institutes': all_institutes,
        'user_tagged_inst_ids': user_tagged_inst_ids,
        'user_search': user_search,
    })


def advance_date_by_years(orig_date, years=1):
    """Safely advance date by N years, handling leap years (e.g., Feb 29 -> Feb 28)."""
    if not orig_date:
        return orig_date
    try:
        return orig_date.replace(year=orig_date.year + years)
    except ValueError:
        return orig_date.replace(year=orig_date.year + years, day=28)


@login_required
def delete_fee_collection(request):
    """
    Delete collected fee entries / receipts from the backend.
    Enforces perm_delete_fee_collection privilege. Supports single receipt,
    bulk selected receipts, or single payment id.
    Restores student pending dues automatically.
    """
    if request.method != 'POST':
        messages.error(request, "Invalid request method.")
        return redirect(request.META.get('HTTP_REFERER', 'receipt_list'))

    if not (request.user.is_superuser or request.user.has_privilege('perm_delete_fee_collection')):
        messages.error(request, "Permission Denied: You do not have privilege to delete fee collections & receipts.")
        return redirect(request.META.get('HTTP_REFERER', 'receipt_list'))

    institute = get_current_institute(request)
    receipt_number = request.POST.get('receipt_number')
    admission_id = clean_id_param(request.POST.get('admission_id'))
    selected_receipts = request.POST.getlist('selected_receipts')
    payment_id = request.POST.get('payment_id')

    payments_qs = StudentFeePayment.objects.none()
    q_filter = Q()
    has_filter = False

    if receipt_number and receipt_number.strip():
        if admission_id:
            q_filter |= Q(receipt_number=receipt_number.strip(), admission_id=admission_id)
        else:
            q_filter |= Q(receipt_number=receipt_number.strip())
        has_filter = True

    if selected_receipts:
        for r in selected_receipts:
            if r and r.strip():
                raw = r.strip()
                if '||' in raw:
                    rcpt_part, adm_part = raw.split('||', 1)
                    adm_clean = clean_id_param(adm_part)
                    if rcpt_part.strip() and adm_clean:
                        q_filter |= Q(receipt_number=rcpt_part.strip(), admission_id=adm_clean)
                        has_filter = True
                        continue
                q_filter |= Q(receipt_number=raw)
                has_filter = True

    if has_filter:
        payments_qs = StudentFeePayment.objects.filter(
            admission__application__institute=institute
        ).filter(q_filter)
    elif payment_id:
        payments_qs = StudentFeePayment.objects.filter(
            admission__application__institute=institute,
            id=payment_id
        )

    if not payments_qs.exists():
        messages.warning(request, "No matching fee collection records found to delete.")
        return redirect(request.META.get('HTTP_REFERER', 'receipt_list'))

    deleted_count = payments_qs.count()
    total_amount = sum(float(p.amount_paid + p.fine_paid) for p in payments_qs)
    receipts_list = list(payments_qs.values_list('receipt_number', flat=True).distinct())

    # Perform soft-deletion / cancellation to retain audit history
    reason = request.POST.get('cancellation_reason', '').strip() or f"Cancelled/Deleted by {request.user.username}"
    payments_qs.update(
        is_cancelled=True,
        cancelled_at=timezone.now(),
        cancellation_reason=reason
    )

    log_activity(
        user=request.user,
        module="Fee Management",
        activity=f"Cancelled/Deleted {len(receipts_list)} fee receipt(s) ({', '.join([str(x) for x in receipts_list[:10]])}) totaling ₹{total_amount:.2f}. Restored student dues.",
        institute=institute
    )

    messages.success(request, f"Successfully marked {len(receipts_list)} fee receipt(s) / {deleted_count} collection entry(s) totaling ₹{total_amount:.2f} as Cancelled / Deleted. Outstanding dues and student ledger have been restored.")
    return redirect(request.META.get('HTTP_REFERER', 'receipt_list'))


@login_required
def duplicate_fee_structures_institute_view(request):
    """
    Allow institute admins to duplicate fee structures by year within their active institute.
    Copies FeeStructure along with all FeeHead items, advancing dates by 1 or more years.
    """
    institute = get_current_institute(request)
    if not (request.user.is_superuser or request.user.role == 'employee'):
        messages.error(request, "Permission denied.")
        return redirect('dashboard')

    academic_years = AcademicYear.objects.filter(institute=institute).order_by('-name')
    courses = Course.objects.filter(institute=institute).order_by('name')

    if request.method == 'POST':
        source_year_id = clean_id_param(request.POST.get('source_year'))
        target_year_id = clean_id_param(request.POST.get('target_year'))
        course_id = clean_id_param(request.POST.get('course'))
        advance_years = int(request.POST.get('advance_years', 1) or 1)
        skip_existing = request.POST.get('skip_existing') == 'on'

        if not source_year_id or not target_year_id:
            messages.error(request, "Please select both Source and Target Academic Years.")
            return redirect('duplicate_fee_structures_institute')

        if source_year_id == target_year_id:
            messages.error(request, "Source and Target Academic Years cannot be identical.")
            return redirect('duplicate_fee_structures_institute')

        source_year = get_object_or_404(AcademicYear, id=source_year_id, institute=institute)
        target_year = get_object_or_404(AcademicYear, id=target_year_id, institute=institute)

        structures_qs = FeeStructure.objects.filter(academic_year=source_year, institute=institute)
        if course_id:
            structures_qs = structures_qs.filter(course_id=course_id)

        if not structures_qs.exists():
            messages.warning(request, f"No fee structures found for {source_year.name}.")
            return redirect('duplicate_fee_structures_institute')

        created_count = 0
        skipped_count = 0
        heads_count = 0

        for struct in structures_qs:
            exists = FeeStructure.objects.filter(
                academic_year=target_year,
                institute=institute,
                course=struct.course,
                class_obj=struct.class_obj,
                class_year=struct.class_year,
                fee_category=struct.fee_category
            ).exists()

            if exists:
                if skip_existing:
                    skipped_count += 1
                    continue

            new_struct = FeeStructure.objects.create(
                academic_year=target_year,
                institute=institute,
                course=struct.course,
                class_obj=struct.class_obj,
                class_year=struct.class_year,
                fee_category=struct.fee_category
            )
            created_count += 1

            for head in struct.heads.all():
                new_start = advance_date_by_years(head.start_date, advance_years)
                new_due = advance_date_by_years(head.due_date, advance_years)
                FeeHead.objects.create(
                    fee_structure=new_struct,
                    fee_type=head.fee_type,
                    amount=head.amount,
                    start_date=new_start,
                    due_date=new_due,
                    fine_amount=head.fine_amount,
                    is_active=head.is_active
                )
                heads_count += 1

        log_activity(
            user=request.user,
            module="Fee Configuration",
            activity=f"Duplicated {created_count} fee structures ({heads_count} heads) from {source_year.name} to {target_year.name} (Skipped {skipped_count})",
            institute=institute
        )

        messages.success(request, f"Successfully duplicated {created_count} fee structures with {heads_count} fee heads from {source_year.name} to {target_year.name}! (Skipped {skipped_count} existing)")
        return redirect('duplicate_fee_structures_institute')

    year_stats = []
    for y in academic_years:
        count = FeeStructure.objects.filter(academic_year=y, institute=institute).count()
        year_stats.append({'year': y, 'count': count})

    return render(request, 'institute/duplicate_fee_structures.html', {
        'academic_years': academic_years,
        'courses': courses,
        'year_stats': year_stats,
        'active_tab': 'duplicate_structures',
    })




