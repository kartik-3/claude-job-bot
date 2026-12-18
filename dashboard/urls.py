from django.urls import path
from . import views

urlpatterns = [
    path("api/jobs/", views.jobs_list),
    # DELETE with a confirm token; must precede the <job_id> route
    path("api/jobs/clear/", views.jobs_clear),
    path("api/jobs/<str:job_id>/", views.job_update),
    path("api/tasks/", views.tasks_list),
    path("api/tasks/discover/", views.task_discover),
    path("api/tasks/evaluate/", views.task_evaluate),
    path("api/tasks/regate/", views.task_regate),
    path("api/tasks/tailor/", views.task_tailor),
    path("api/tasks/apply/", views.task_apply),
    path("api/tasks/<str:task_id>/", views.task_detail),
    path("api/tasks/<str:task_id>/cancel/", views.task_cancel),
    path("api/status/", views.status_view),
    path("api/report/", views.report_view),
]
