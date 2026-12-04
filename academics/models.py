import datetime
from django.db import models
from institutes.models import Institute


#  NEW: COURSE CATEGORY
class CourseCategory(models.Model):
    name = models.CharField(max_length=255)
    
    def __str__(self):
        return self.name


#  NEW: COURSE SUB-CATEGORY (HIERARCHY)
class CourseSubCategory(models.Model):
    category = models.ForeignKey(
        CourseCategory, 
        on_delete=models.CASCADE, 
        related_name='subcategories'
    )
    name = models.CharField(max_length=255) # e.g., 1st Semester, Year 1
    
    def __str__(self):
        return f"{self.category.name} - {self.name}"


#  COURSE
class Course(models.Model):
    institute = models.ForeignKey(
        Institute,
        on_delete=models.CASCADE,
        related_name='courses'
    )
    name = models.CharField(max_length=255)
    
    category = models.ForeignKey(
        CourseCategory, 
        on_delete=models.SET_NULL, 
        null=True, 
        blank=True, 
        related_name='courses'
    )

    course_code = models.CharField(max_length=20, unique=True, null=True, blank=True)
    
    # To be removed after data migration
    course_category_type = models.CharField(max_length=10, default='semester', blank=True, null=True)
    course_category_labels = models.TextField(blank=True, null=True)

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return f"{self.name} ({self.course_code})" if self.course_code else self.name


#  FORM SECTION
class FormSection(models.Model):
    name = models.CharField(max_length=255)
    order = models.IntegerField(default=0)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ['order']


#  APPLICATION FORM
class ApplicationForm(models.Model):
    course = models.OneToOneField(
        Course,
        on_delete=models.CASCADE,
        related_name='form'
    )
    title = models.CharField(max_length=255)
    registration_fee = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    payment_config = models.ForeignKey(
        'applications.PaymentConfig', 
        on_delete=models.SET_NULL, 
        null=True, 
        blank=True,
        related_name='forms'
    )
    is_active = models.BooleanField(default=True)
    
    # NEW: CUSTOM NOTIFICATION MESSAGE
    notification_message = models.TextField(blank=True, null=True, help_text="Shown at the top of the student portal")
    
    # NEW: ACADEMIC YEAR FILTERING
    academic_year = models.ForeignKey(
        'institutes.AcademicYear', 
        on_delete=models.SET_NULL, 
        null=True, 
        blank=True,
        related_name='active_forms'
    )

    def __str__(self):
        return self.title


#  NEW: APPLICATION FEE TYPES (BY CATEGORY)
class ApplicationFeeType(models.Model):
    form = models.ForeignKey(
        ApplicationForm, 
        on_delete=models.CASCADE, 
        related_name='fee_types'
    )
    name = models.CharField(max_length=100, help_text="e.g. General, Orphan, Ex-Service")
    amount = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return f"{self.form.title} - {self.name} (₹{self.amount})"


#  FIELD TYPES
FIELD_TYPES = (
    ('text', 'Text'),
    ('number', 'Number'),
    ('date', 'Date'),
    ('textarea', 'Textarea'),
    ('select', 'Dropdown'),
    ('radio', 'Radio'),
    ('checkbox', 'Checkbox'),
    ('file', 'File Upload'),
)


#  FORM FIELD
class FormField(models.Model):
    form = models.ForeignKey(
        ApplicationForm,
        on_delete=models.CASCADE,
        related_name='fields'
    )
    section = models.ForeignKey(
        FormSection,
        on_delete=models.CASCADE,
        related_name='fields'
    )

    label = models.CharField(max_length=255)
    field_type = models.CharField(max_length=50, choices=FIELD_TYPES)
    is_photo = models.BooleanField(default=False)
    is_signature = models.BooleanField(default=False)
    placeholder = models.CharField(max_length=255, blank=True, null=True)
    required = models.BooleanField(default=False)
    order = models.IntegerField(default=0)
    is_name_field = models.BooleanField(
        default=False,
        help_text="Check this if this field is Student Name"
    )

    depends_on = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='dependent_fields'
    )
    depends_value = models.CharField(
        max_length=255,
        blank=True,
        null=True
    )

    def __str__(self):
        return self.label

    class Meta:
        ordering = ['order']


# OPTIONS
class FieldOption(models.Model):
    field = models.ForeignKey(
        FormField,
        on_delete=models.CASCADE,
        related_name='options'
    )
    value = models.CharField(max_length=255)
    display_text = models.CharField(max_length=255)

    def __str__(self):
        return f"{self.field.label} - {self.display_text}"


# QUALIFYING EXAM
class QualifyingExam(models.Model):
    name = models.CharField(max_length=255)
    
    # NEW: COURSE MAPPING
    course = models.ForeignKey(
        Course, 
        on_delete=models.SET_NULL, 
        null=True, 
        blank=True, 
        related_name='qualifying_exams'
    )

    def __str__(self):
        if self.course:
            return f"{self.name} - {self.course.name}"
        return self.name


# ✅ SUBJECTS
class ExamSubject(models.Model):
    exam = models.ForeignKey(
        QualifyingExam,
        on_delete=models.CASCADE,
        related_name='subjects'
    )
    name = models.CharField(max_length=255)
    max_marks = models.IntegerField(default=100)
    
    # NEW: PASS MARK CONFIGURATION
    pass_mark = models.IntegerField(default=35)

    include_in_rank = models.BooleanField(default=True)
    is_main_subject = models.BooleanField(default=False)
    is_sub_subject = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.exam.name} - {self.name}"


# ✅ NEW: CLASS MODEL
class Class(models.Model):
    institute = models.ForeignKey(Institute, on_delete=models.CASCADE, related_name='classes')
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name='classes')
    academic_year = models.ForeignKey('institutes.AcademicYear', on_delete=models.CASCADE, related_name='classes')
    
    # period = Category/Year/Semester level (e.g., Year 1, Sem 1)
    period = models.ForeignKey(CourseSubCategory, on_delete=models.SET_NULL, null=True, blank=True, related_name='classes')
    
    name = models.CharField(max_length=100) # e.g., Class A, Division B
    
    # NEW: CATEGORY LINK
    category = models.ForeignKey(CourseCategory, on_delete=models.SET_NULL, null=True, blank=True, related_name='classes')

    class Meta:
        verbose_name_plural = "Classes"
        ordering = ['-id']

    def __str__(self):
        period_name = self.period.name if self.period else "General"
        return f"{self.name} ({self.course.name} - {period_name})"


# ✅ NEW: SUBJECT MODEL
class Subject(models.Model):
    institute = models.ForeignKey(Institute, on_delete=models.CASCADE, related_name='all_subjects')
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name='course_subjects')
    
    # Optional period link for filtering
    period = models.ForeignKey(CourseSubCategory, on_delete=models.SET_NULL, null=True, blank=True, related_name='period_subjects')
    
    name = models.CharField(max_length=255)
    subject_code = models.CharField(max_length=50, blank=True, null=True)
    
    # NEW: CATEGORY LINK
    category = models.ForeignKey(CourseCategory, on_delete=models.SET_NULL, null=True, blank=True, related_name='period_subjects_v2')
    
    # Linked to classes
    classes = models.ManyToManyField(Class, related_name='subjects', blank=True)

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return f"{self.name} ({self.course.name})"


# ✅ RELATIONSHIP PORTAL: NOTICE BOARD
class NoticeBoard(models.Model):
    institute = models.ForeignKey(Institute, on_delete=models.CASCADE, related_name='notices')
    title = models.CharField(max_length=255)
    content = models.TextField()
    
    # Targeting
    course = models.ForeignKey(Course, on_delete=models.CASCADE, null=True, blank=True, related_name='notices')
    assigned_class = models.ForeignKey(Class, on_delete=models.CASCADE, null=True, blank=True, related_name='notices')
    
    file_attachment = models.FileField(upload_to='notices/', null=True, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return self.title


# ✅ RELATIONSHIP PORTAL: TIMETABLE
class Timetable(models.Model):
    assigned_class = models.OneToOneField(Class, on_delete=models.CASCADE, related_name='timetable')
    image_file = models.ImageField(upload_to='timetables/', help_text="Upload a clean image of the class timetable")
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Timetable - {self.assigned_class.name}"


# ✅ RELATIONSHIP PORTAL: ACADEMIC RESULTS
class AcademicResult(models.Model):
    admission = models.ForeignKey('applications.Admission', on_delete=models.CASCADE, related_name='results')
    subject = models.ForeignKey(Subject, on_delete=models.CASCADE, related_name='student_results')
    
    # Semester/Period link
    period = models.ForeignKey(CourseSubCategory, on_delete=models.CASCADE, related_name='period_results')
    
    marks_obtained = models.DecimalField(max_digits=5, decimal_places=2)
    max_marks = models.IntegerField(default=100)
    remarks = models.CharField(max_length=255, blank=True, null=True)
    
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('admission', 'subject', 'period')
        ordering = ['period', 'subject']

    def __str__(self):
        return f"{self.admission.application.student.username} - {self.subject.name}"


# ✅ RELATIONSHIP PORTAL: STUDENT DOCUMENTS
class StudentDocument(models.Model):
    admission = models.ForeignKey('applications.Admission', on_delete=models.CASCADE, related_name='uploaded_documents')
    title = models.CharField(max_length=255) # e.g. "Identity Card Copy"
    doc_type = models.CharField(max_length=100, default='Other', blank=True, null=True, help_text="Category: Student ID Card, Marksheet, TC, etc.")
    file = models.FileField(upload_to='student_docs/')
    uploaded_at = models.DateTimeField(auto_now_add=True)
    uploaded_by = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='uploaded_student_documents')
    is_teacher_uploaded = models.BooleanField(default=False, db_index=True, help_text="True if uploaded by teacher/institute staff")

    class Meta:
        ordering = ['-uploaded_at']

    def __str__(self):
        return f"{self.title} ({self.doc_type}) - {self.admission.application.student.username}"



class ClassYear(models.Model):
    class_obj = models.ForeignKey(Class, on_delete=models.CASCADE, related_name='class_years')
    name = models.CharField(max_length=100, help_text="e.g., Year 1, Year 2, Year 3, Semester 1")
    is_active = models.BooleanField(default=True)
    class Meta:
        verbose_name = "Class Year"
        verbose_name_plural = "Class Years"
        ordering = ['name']
    def __str__(self):
        return f"{self.class_obj.name} - {self.name}"

class FeeCategoryMaster(models.Model):
    name = models.CharField(max_length=100, help_text="e.g., General, Sponsorship, Orphan, Fee Waiver")
    description = models.TextField(blank=True, null=True)
    discount_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=0.00, help_text="Percentage discount (0.00 to 100.00)")
    is_active = models.BooleanField(default=True)
    class Meta:
        verbose_name = "Fee Category Master"
        verbose_name_plural = "Fee Category Masters"
    def __str__(self):
        return f"{self.name} ({self.discount_percentage}%)"

class FeeType(models.Model):
    name = models.CharField(max_length=100, unique=True, help_text="e.g., Tuition Fee, Sports Fee, Hostel Fee")
    description = models.TextField(blank=True, null=True)
    is_discountable = models.BooleanField(default=True, help_text="Is this fee type eligible for category/custom discounts?")
    is_active = models.BooleanField(default=True)
    class Meta:
        verbose_name = "Fee Type"
        verbose_name_plural = "Fee Types"
    def __str__(self):
        return self.name

class FeeStructure(models.Model):
    academic_year = models.ForeignKey('institutes.AcademicYear', on_delete=models.CASCADE, related_name='fee_structures')
    institute = models.ForeignKey('institutes.Institute', on_delete=models.CASCADE, related_name='fee_structures')
    course = models.ForeignKey('academics.Course', on_delete=models.CASCADE, related_name='fee_structures')
    class_obj = models.ForeignKey('academics.Class', on_delete=models.CASCADE, related_name='fee_structures')
    class_year = models.ForeignKey(ClassYear, on_delete=models.CASCADE, related_name='fee_structures')
    fee_category = models.ForeignKey(FeeCategoryMaster, on_delete=models.CASCADE, related_name='fee_structures')
    auto_assign = models.BooleanField(
        default=False,
        verbose_name="Auto Assign to Class Students",
        help_text="If checked, automatically assigns this fee structure to all students in the selected class. If unchecked (default), fee structure must be assigned individually under Student Fee Ledger."
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        verbose_name = "Fee Structure"
        verbose_name_plural = "Fee Structures"
        unique_together = ('academic_year', 'institute', 'course', 'class_obj', 'class_year', 'fee_category')
    def __str__(self):
        return f"{self.course.name} - {self.class_obj.name} ({self.class_year.name}) - {self.fee_category.name}"

    def assign_to_class_students(self):
        """Auto-assigns this fee structure only to active students matching this exact class, class_year, and fee_category (or unassigned category) without altering students' class/semester."""
        if not self.class_obj or not self.class_year or not self.fee_category:
            return 0
        from applications.models import Admission
        from django.db.models import Q
        admissions_qs = Admission.objects.filter(
            status='active',
            assigned_class_year=self.class_year,
        ).filter(
            Q(assigned_class=self.class_obj) | Q(assigned_class__isnull=True)
        ).filter(
            Q(assigned_fee_category=self.fee_category) | Q(assigned_fee_category__isnull=True)
        )
        if self.course:
            admissions_qs = admissions_qs.filter(selected_course=self.course)
        if self.institute:
            admissions_qs = admissions_qs.filter(
                Q(application__institute=self.institute) | Q(selected_course__institute=self.institute)
            )
        if self.academic_year:
            admissions_qs = admissions_qs.filter(
                Q(application__academic_year=self.academic_year) | Q(application__academic_year__isnull=True)
            )
        return admissions_qs.update(
            assigned_class=self.class_obj,
            assigned_fee_category=self.fee_category
        )

class FeeHead(models.Model):
    fee_structure = models.ForeignKey(FeeStructure, on_delete=models.CASCADE, related_name='heads')
    fee_type = models.ForeignKey(FeeType, on_delete=models.PROTECT, related_name='fee_heads')
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    start_date = models.DateField()
    due_date = models.DateField()
    fine_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, help_text="Fine to apply after due date")
    is_active = models.BooleanField(default=True)
    class Meta:
        verbose_name = "Fee Head / Structure Item"
        verbose_name_plural = "Fee Heads / Structure Items"
    def __str__(self):
        return f"{self.fee_type.name}: ₹{self.amount}"

class StudentFeePayment(models.Model):
    admission = models.ForeignKey('applications.Admission', on_delete=models.CASCADE, related_name='fee_payments')
    fee_head = models.ForeignKey(FeeHead, on_delete=models.PROTECT, related_name='payments')
    amount_paid = models.DecimalField(max_digits=10, decimal_places=2)
    fine_paid = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    discount_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, help_text="Discount / Concession applied on this transaction")
    discount_reason = models.CharField(max_length=255, blank=True, null=True, help_text="Reason for discount concession")
    payment_date = models.DateField(default=datetime.date.today)
    payment_mode = models.CharField(
        max_length=50, 
        choices=[('cash', 'Cash'), ('online', 'Online'), ('bank_transfer', 'Bank Transfer')], 
        default='cash'
    )
    reference_no = models.CharField(max_length=100, blank=True, null=True, help_text="Receipt, Transaction ID, etc.")
    receipt_number = models.CharField(max_length=50, blank=True, null=True, db_index=True, help_text="Receipt number for fee payment transaction")
    is_cancelled = models.BooleanField(default=False, db_index=True)
    cancelled_at = models.DateTimeField(blank=True, null=True)
    cancellation_reason = models.TextField(blank=True, null=True)
    remarks = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def display_discount_reason(self):
        if self.discount_reason:
            return self.discount_reason
        if self.admission and self.admission.discount_reason:
            return self.admission.discount_reason
        if self.remarks and '[Discount:' in self.remarks:
            return self.remarks
        return "-"

    class Meta:
        verbose_name = "Student Fee Payment"
        verbose_name_plural = "Student Fee Payments"
    def __str__(self):
        return f"{self.admission.registration_id or self.id} - {self.fee_head.fee_type.name} - ₹{self.amount_paid}"


# ✅ NEW: STUDENT ATTENDANCE MODEL
class StudentAttendance(models.Model):
    STATUS_CHOICES = (
        ('present', 'Present'),
        ('absent', 'Absent'),
        ('half_day', 'Half Day'),
        ('leave', 'On Leave'),
    )
    admission = models.ForeignKey('applications.Admission', on_delete=models.CASCADE, related_name='attendances')
    date = models.DateField(db_index=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='present')
    remarks = models.CharField(max_length=255, blank=True, null=True)
    marked_by = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Student Attendance"
        verbose_name_plural = "Student Attendances"
        unique_together = ('admission', 'date')
        ordering = ['-date']

    def __str__(self):
        return f"{self.admission.registration_id or self.admission.id} - {self.date} ({self.status})"


# ✅ NEW: FEE REFUND REQUEST MODEL
class FeeRefundRequest(models.Model):
    STATUS_CHOICES = (
        ('pending', 'Pending'),
        ('approved', 'Approved'),
        ('cancelled', 'Cancelled'),
    )
    institute = models.ForeignKey(Institute, on_delete=models.CASCADE, related_name='refund_requests')
    admission = models.ForeignKey('applications.Admission', on_delete=models.CASCADE, related_name='refund_requests')
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    reason = models.TextField(help_text="Reason for refund request")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending', db_index=True)
    
    requested_by = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='requested_refunds')
    requested_at = models.DateTimeField(auto_now_add=True)
    
    approved_by = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='approved_refunds')
    approved_at = models.DateTimeField(null=True, blank=True)
    
    cancellation_reason = models.TextField(blank=True, null=True, help_text="Reason if the refund request is cancelled/rejected")
    cancelled_by = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='cancelled_refunds')
    cancelled_at = models.DateTimeField(null=True, blank=True)
    
    receipt_number = models.CharField(max_length=50, blank=True, null=True, db_index=True, help_text="Reference/Refund Receipt Number")

    class Meta:
        verbose_name = "Fee Refund Request"
        verbose_name_plural = "Fee Refund Requests"
        ordering = ['-requested_at']

    def __str__(self):
        return f"Refund Request #{self.id} - {self.admission.registration_id or self.admission.id} - ₹{self.amount} ({self.status})"


class FeeRefundRequestItem(models.Model):
    refund_request = models.ForeignKey(FeeRefundRequest, on_delete=models.CASCADE, related_name='items')
    fee_type = models.ForeignKey(FeeType, on_delete=models.CASCADE, related_name='refund_items')
    amount = models.DecimalField(max_digits=10, decimal_places=2)

    class Meta:
        verbose_name = "Fee Refund Request Item"
        verbose_name_plural = "Fee Refund Request Items"

    def __str__(self):
        return f"Refund #{self.refund_request.id} - {self.fee_type.name}: ₹{self.amount}"


class TransferredFee(models.Model):
    institute = models.ForeignKey(Institute, on_delete=models.CASCADE, related_name='transferred_fees')
    admission = models.ForeignKey('applications.Admission', on_delete=models.CASCADE, related_name='transferred_fees')
    source_academic_year = models.ForeignKey('institutes.AcademicYear', on_delete=models.CASCADE, related_name='transferred_out_fees')
    target_academic_year = models.ForeignKey('institutes.AcademicYear', on_delete=models.CASCADE, related_name='transferred_in_fees')
    original_due_amount = models.DecimalField(max_digits=10, decimal_places=2)
    discount_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    discount_reason = models.CharField(max_length=255, blank=True, null=True)
    transferred_amount = models.DecimalField(max_digits=10, decimal_places=2, help_text="Net amount added to current year arrears")
    status = models.CharField(max_length=20, default='approved')
    remarks = models.TextField(blank=True, null=True)
    transferred_by = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='transferred_fees_actions')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Transferred Fee"
        verbose_name_plural = "Transferred Fees"
        ordering = ['-created_at']

    def __str__(self):
        return f"Transfer #{self.id} - {self.admission.registration_id or self.admission.id} - ₹{self.transferred_amount}"


# ✅ ACADEMIC CALENDAR & UPCOMING EVENTS
class AcademicEvent(models.Model):
    EVENT_TYPES = (
        ('holiday', 'Holiday'),
        ('exam', 'Examination'),
        ('event', 'Academic Event / Function'),
        ('reminder', 'Reminder / Meeting'),
    )
    institute = models.ForeignKey(Institute, on_delete=models.CASCADE, related_name='academic_events')
    academic_year = models.ForeignKey('institutes.AcademicYear', on_delete=models.SET_NULL, null=True, blank=True, related_name='academic_events')
    title = models.CharField(max_length=255)
    event_type = models.CharField(max_length=50, choices=EVENT_TYPES, default='event')
    start_date = models.DateField(db_index=True)
    end_date = models.DateField(null=True, blank=True)
    description = models.TextField(blank=True, null=True)
    is_holiday = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='created_events')

    class Meta:
        ordering = ['start_date', 'id']
        verbose_name = "Academic Event"
        verbose_name_plural = "Academic Events"

    def __str__(self):
        return f"{self.title} ({self.start_date})"


# ✅ STUDENT ACADEMIC YEAR FEE ASSIGNMENT (PERSISTENT PER ACADEMIC YEAR)
class StudentAcademicYearFee(models.Model):
    admission = models.ForeignKey('applications.Admission', on_delete=models.CASCADE, related_name='academic_year_fees')
    academic_year = models.ForeignKey('institutes.AcademicYear', on_delete=models.CASCADE, related_name='student_academic_fees')
    assigned_class = models.ForeignKey(Class, on_delete=models.SET_NULL, null=True, blank=True, related_name='student_academic_fees')
    assigned_class_year = models.ForeignKey(ClassYear, on_delete=models.SET_NULL, null=True, blank=True, related_name='student_academic_fees')
    assigned_fee_category = models.ForeignKey(FeeCategoryMaster, on_delete=models.SET_NULL, null=True, blank=True, related_name='student_academic_fees')
    custom_discount_percentage = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Overrides fee category discount head percentage if set"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Student Academic Year Fee Assignment"
        verbose_name_plural = "Student Academic Year Fee Assignments"
        unique_together = ('admission', 'academic_year')

    def __str__(self):
        ay_name = self.academic_year.name if self.academic_year else "No Year"
        return f"{self.admission} [{ay_name}]"



