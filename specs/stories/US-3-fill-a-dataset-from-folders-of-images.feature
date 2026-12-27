# status: verified
# card: PM-225
# specs: [IO-37, IO-53, IO-72, IO-74, IO-101, IO-102, IO-103, API-6, API-10]
# allowed_paths: []
# replaces: []
@US-3
Feature: Fill a dataset from folders of images
  As a person who prepares a dataset, I want to create it from a folder of images through the Pixano API
  and to add another folder to it later, so that my dataset grows as my images arrive.

  Pixano makes one record for each image.
  To import a folder, I upload it, review the plan, then confirm the import.

  Out of scope: a name that is already taken, a dataset that does not exist (US-4),
  access during an import (US-5), adding images that the dataset already holds,
  replacing a dataset and the Library interface.

  Background:
    Given my Pixano library is empty
    And my folder "monday" holds 3 images
    And my folder "tuesday" holds 2 other images
    And I have chosen not to compute embeddings or statistics after an import

  @AC-1
  Scenario: A new dataset holds the images of my folder
    When I import "monday" into a new dataset "pets"
    And I follow the import job to its final status
    Then the final status of that job is "done"
    And my library holds exactly one dataset, named "pets"
    And "pets" holds each image of "monday" exactly once, and no other image

  @AC-2
  Scenario: Adding a folder fills the same dataset
    Given I have imported "monday" into a new dataset "pets"
    When I add "tuesday" to the dataset "pets"
    And I follow the import job to its final status
    Then the final status of that job is "done"
    And my library holds exactly one dataset, named "pets"
    And "pets" has the same ID as before
    And "pets" holds each image of "monday" and "tuesday" exactly once, and no other image

  @AC-3
  Scenario: My dataset is still there after a restart
    Given I have imported "monday" into a new dataset "pets"
    When I restart Pixano
    Then my library holds exactly one dataset, named "pets"
    And "pets" has the same ID as before
    And "pets" holds each image of "monday" exactly once, and no other image
