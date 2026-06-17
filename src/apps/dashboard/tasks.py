from celery import shared_task
from django.core.exceptions import ObjectDoesNotExist


@shared_task
def generate_product_task(product_id):
    from apps.dashboard import views
    from apps.products.models import Product

    try:
        product = Product.objects.only('id', 'prompt_preset_id').get(id=product_id)
    except ObjectDoesNotExist:
        return None

    if product.prompt_preset_id:
        views._run_preset_generation(product_id)
    else:
        views._run_generation_v2(product_id, 0)
    return product_id


@shared_task
def run_deferred_generation_batch_task(jobs, job_file=''):
    from apps.dashboard import views

    views._run_deferred_generation_batch(jobs, job_file)
    return len(jobs)


@shared_task
def run_deferred_pod_generation_batch_task(jobs, job_file=''):
    from apps.dashboard import views

    views._run_deferred_pod_generation_batch(jobs, job_file)
    return len(jobs)


@shared_task
def run_text_backfill_batch_task(product_ids):
    from apps.dashboard import views

    views._run_text_backfill_batch(product_ids)
    return len(product_ids)


@shared_task
def complete_pod_text_task(product_id, base_seed=0):
    from apps.dashboard import views

    views._run_pod_text_completion(product_id, base_seed)
    return product_id
