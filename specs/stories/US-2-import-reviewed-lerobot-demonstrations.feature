# status: ready
# card: PM-169
# specs: [IO-5, IO-19, IO-22, IO-45, IO-46, IO-53, IO-56, IO-72, IO-74, IO-101, IO-102, IO-103, API-6, API-10, API-12, API-22]
# allowed_paths: []
# replaces: []
@US-2
Feature: Import the reviewed demonstrations into a new dataset
  As a robotics researcher, I want to confirm the plan and follow the import
  so that I can find my demonstrations in Pixano with both camera views.

  This story covers the HTTP API. I use POST /io/imports with the plan_id
  and the same spec I used for POST /io/analyze. I set compute_embeddings
  and compute_statistics to false. I follow the job with GET /io/jobs/{job_id}.
  I find the dataset ID by name with GET /datasets. Each demonstration has
  one task in its tasks list.

  Out of scope: adding to an existing dataset, access during the copy,
  playback, preprocessing and the Library interface.

  Background:
    Given my Pixano library is empty
    And my local LeRobot v3 folder contains these demonstrations filmed by the "front" and "wrist" cameras
      | episode_index | task             | length |
      | 0             | Pick up the cup  | 30     |
      | 1             | Put down the cup | 45     |
    And I have uploaded the folder to Pixano
    And I have chosen to create "kitchen_manipulation" with a copy of the media and automatic format detection
    And I have reviewed the saved plan for this upload

  @AC-1
  Scenario: I can follow the import from confirmation to completion
    When I confirm the reviewed plan
    Then Pixano answers with HTTP 202
    And the answer includes an import job ID
    When I follow the import job to its final status
    Then the final status of that job is "done"

  @AC-2
  Scenario: I can find my new dataset by name
    When I confirm the reviewed plan
    And I follow the import job to its final status
    And I list my datasets with GET /datasets
    Then the list contains exactly one dataset named "kitchen_manipulation"

  @AC-3
  Scenario: Each demonstration keeps its own task and length
    When I confirm the reviewed plan
    And I follow the import job to its final status
    And I list the records of "kitchen_manipulation" with GET /datasets/{id}/records
    Then the dataset contains exactly these records in any order
      | episode_index | task             | length | split |
      | 0             | Pick up the cup  | 30     | train |
      | 1             | Put down the cup | 45     | train |

  @AC-4
  Scenario: The dataset keeps both camera names from the plan
    When I confirm the reviewed plan
    And I follow the import job to its final status
    And I read "kitchen_manipulation" with GET /datasets/{id}
    Then the camera views in the dataset are exactly "front" and "wrist"
