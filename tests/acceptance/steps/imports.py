# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Imports: the folders of images, the requests that import them, and their jobs."""

from pytest_bdd import given, then, when

from tests.acceptance.helpers import (
    ask_to_import,
    final_job,
    id_of_dataset,
    import_folder,
    refusal,
    says_name,
    sentence,
    write_images,
)


@given(sentence('my folder "{folder:Text}" holds {count:d} images'))
@given(sentence('my folder "{folder:Text}" holds {count:d} other images'))
def my_folder_holds_images(folders, folder, count):
    """Writes a folder of that many images, which no other folder holds."""
    write_images(folders / folder, count)


@given("I have chosen not to compute embeddings or statistics after an import", target_fixture="follow_ups")
def no_embeddings_and_no_statistics():
    """Gives what each import request of the scenario says of the embeddings and the statistics."""
    return {"compute_embeddings": False, "compute_statistics": False}


@given(sentence('I have imported "{folder:Text}" into a new dataset "{dataset:Text}"'))
def i_have_imported_into_a_new_dataset(api, folders, follow_ups, earlier_jobs, earlier_ids, folder, dataset):
    """Imports the folder through the REST API, waits until its job is done, and keeps the ID of the dataset."""
    earlier_jobs.append(import_folder(api, folders / folder, dataset, follow_ups=follow_ups))
    earlier_ids[dataset] = id_of_dataset(api, dataset)


@when(sentence('I ask to import "{folder:Text}" into a new dataset "{dataset:Text}"'), target_fixture="answer")
@when(sentence('I import "{folder:Text}" into a new dataset "{dataset:Text}"'), target_fixture="answer")
def import_into_a_new_dataset(api, folders, follow_ups, folder, dataset):
    """Uploads the folder, asks for its plan, and confirms its import into a new dataset."""
    return ask_to_import(api, folders / folder, dataset, mode="create", follow_ups=follow_ups)


@when(sentence('I ask to add "{folder:Text}" to the dataset "{dataset:Text}"'), target_fixture="answer")
@when(sentence('I add "{folder:Text}" to the dataset "{dataset:Text}"'), target_fixture="answer")
def add_to_a_dataset(api, folders, follow_ups, folder, dataset):
    """Uploads the folder, asks for its plan, and confirms its addition to a dataset."""
    return ask_to_import(api, folders / folder, dataset, mode="add", follow_ups=follow_ups)


@when("I follow the import job to its final status", target_fixture="job")
def follow_the_import_job(api, answer):
    """Asks for the job of the last import until it ends. An import that was refused has no job."""
    return final_job(api, answer.json()["job_id"]) if answer.status_code == 202 else None


@then(sentence('my request is refused with the status {status:d} and the code "{code:Text}"'))
def my_request_is_refused_with_a_code(answer, status, code):
    """Checks the HTTP status code of the last answer, and the code of its error."""
    assert answer.status_code == status, answer.text
    assert refusal(answer).get("code") == code


@then(sentence('my request is refused with the status {status:d} and a message that names "{name:Text}"'))
def my_request_is_refused_with_a_message(answer, status, name):
    """Checks the HTTP status code of the last answer, and that the message of its error holds the whole name."""
    assert answer.status_code == status, answer.text
    message = refusal(answer)["message"]
    assert says_name(message, name), message


@then("no import job was started for that request")
def no_import_job_was_started(api, earlier_jobs):
    """Checks that the REST API lists no other job than those of the earlier imports."""
    assert [job for job in api.get("/io/jobs").json() if job["job_id"] not in earlier_jobs] == []


@then(sentence('the final status of that job is "{status:Text}"'))
def the_final_status_of_the_job(answer, job, status):
    """Checks how the job that was followed ended."""
    assert job is not None, f"The import was refused, so it has no job: {answer.status_code} {answer.text}"
    assert job["status"] == status, job["error"]
