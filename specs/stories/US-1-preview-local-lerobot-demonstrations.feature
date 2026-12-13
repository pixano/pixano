# status: ready
# card: PM-168
# specs: [IO-5, IO-9, IO-14, IO-15, IO-18, IO-45, IO-46, IO-102, IO-103, API-10]
# allowed_paths: []
# replaces: []
@US-1
Feature: Preview local LeRobot demonstrations before importing
  As a robotics researcher, I want to check the episodes and cameras through the Pixano API
  so that I can tell whether I picked the right recording session before I import it.

  Each episode's task list contains only the task shown for that episode.
  Length is the number of frames per camera.

  Out of scope: starting the import, adding to an existing dataset and the Library interface.

  Background:
    Given my Pixano library is empty
    And my local LeRobot v3 folder contains these demonstrations, filmed by the cameras "observation.images.front" and "observation.images.wrist"
      | episode index | task             | length |
      | 0             | Pick up the cup  | 30     |
      | 1             | Put down the cup | 45     |
    And I have uploaded the folder to Pixano
    And I have chosen to create "kitchen_manipulation" with a copy of the media and automatic format detection

  @AC-1
  Scenario: The plan identifies the format and counts each demonstration once
    When I ask Pixano to analyze the folder and save the plan
    Then the plan identifies the format as "lerobot"
    And the plan counts 2 records in the "train" split
    And I receive a plan ID for confirmation

  @AC-2
  Scenario: I can check both camera views before importing
    When I ask Pixano to analyze the folder and save the plan
    Then the camera views in the plan are exactly "front" and "wrist"

  @AC-3
  Scenario: I can recognize both demonstrations by their tasks and lengths
    When I ask Pixano to analyze the folder and save the plan
    Then the plan shows one preview for each of the two episodes
    And each preview shows the task list and length recorded for that episode index

  @AC-4
  Scenario: Reviewing a plan leaves my library empty
    Given I have reviewed the saved plan for this upload
    When I list my datasets
    Then the list of datasets is empty
