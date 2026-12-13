# status: ready
# card: PM-169
# specs: [IO-5, IO-19, IO-22, IO-45, IO-46, IO-53, IO-72, IO-74, IO-101, IO-102, IO-103, API-6, API-10, API-22, API-51, API-54, API-55]
# allowed_paths: []
# replaces: []
@US-2
Feature: Import the reviewed demonstrations into a new dataset
  As a robotics researcher, I want to import the demonstrations I reviewed through the Pixano API
  so that I can inspect each demonstration from both camera views.

  Each episode's task list contains only the task shown for that episode.
  Length is the number of frames per camera.

  Out of scope: adding to an existing dataset, access during the copy,
  playback, preprocessing and the Library interface.

  Background:
    Given my Pixano library is empty
    And my local LeRobot v3 folder contains these demonstrations, filmed by the cameras "observation.images.front" and "observation.images.wrist"
      | episode index | task             | length |
      | 0             | Pick up the cup  | 30     |
      | 1             | Put down the cup | 45     |
    And I have uploaded the folder to Pixano
    And I have chosen to create "kitchen_manipulation" with a copy of the media and automatic format detection
    And I have reviewed the saved plan for this upload
    And I have chosen not to compute embeddings or statistics after the import

  @AC-1
  Scenario: I can follow the import from confirmation to completion
    When I confirm the reviewed plan with the same import settings
    And I follow the import job to its final status
    Then Pixano accepts the import
    And I receive a job I can follow
    And the final status of that job is "done"

  @AC-2
  Scenario: I can find my new dataset by name
    When I confirm the reviewed plan with the same import settings
    And I follow the import job to its final status
    And I list my datasets
    Then the list contains exactly one dataset named "kitchen_manipulation"

  @AC-3
  Scenario: Each demonstration keeps its own task and length
    When I confirm the reviewed plan with the same import settings
    And I follow the import job to its final status
    And I list the records of "kitchen_manipulation"
    Then the dataset contains exactly these records in any order
      | episode index | task             | length | split |
      | 0             | Pick up the cup  | 30     | train |
      | 1             | Put down the cup | 45     | train |

  @AC-4
  Scenario: Both camera views have footage for each demonstration
    When I confirm the reviewed plan with the same import settings
    And I follow the import job to its final status
    And I open the camera previews for the demonstrations in "kitchen_manipulation"
    Then each of the two demonstrations shows a frame of its own "front" footage and one of its own "wrist" footage
