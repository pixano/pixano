# status: ready
# card: PM-226
# specs: [DATA-32, DATA-67, IO-37, IO-53, IO-72, IO-74, IO-101, IO-102, IO-103, IO-147, API-4, API-6, API-10, API-96]
# allowed_paths: [src/pixano/api/**, src/pixano/cli/**, src/pixano/datasets/**, src/pixano/db/**, src/pixano/statistics/**, packages/pixano-worker/**]
# replaces: []
@US-4
Feature: One name, one dataset
  As a person who prepares datasets, I want Pixano to refuse an import that names the wrong dataset as soon as I confirm it,
  so that I never wait for a copy that cannot succeed, and never mix two datasets.

  Creating a dataset and adding to one are two different requests.
  A new dataset needs a name that no other dataset has, letter for letter.
  An addition needs the name of a dataset that exists.
  When Pixano refuses the import, its answer has the status and the code or the message given below.

  Out of scope: replacing a dataset, renaming or deleting one, adding images that the dataset already holds,
  datasets filled by a recorder and the Library interface.

  Background:
    Given my Pixano library is empty
    And my folder "monday" holds 3 images
    And my folder "tuesday" holds 2 other images
    And I have chosen not to compute embeddings or statistics after an import

  @AC-1
  Scenario: A new dataset cannot take a name that is already taken
    Given I have imported "monday" into a new dataset "pets"
    When I ask to import "tuesday" into a new dataset "pets"
    Then my request is refused with the status 409 and the code "name_taken"
    And no import job was started for that request
    And my library holds exactly one dataset, named "pets"
    And "pets" holds each image of "monday" exactly once, and no other image

  @AC-2
  Scenario: I cannot add to a dataset that does not exist
    Given I have imported "monday" into a new dataset "pets"
    When I ask to add "tuesday" to the dataset "birds"
    Then my request is refused with the status 404 and a message that names "birds"
    And no import job was started for that request
    And my library holds exactly one dataset, named "pets"

  @AC-3
  Scenario: Two names that look alike are two datasets
    Given I have imported "monday" into a new dataset "my-pets"
    When I import "tuesday" into a new dataset "my_pets"
    And I follow the import job to its final status
    Then the final status of that job is "done"
    And "my-pets" holds each image of "monday" exactly once, and no other image
    And "my_pets" holds each image of "tuesday" exactly once, and no other image

  @AC-4
  Scenario: A folder copied by hand into the library is not a dataset
    Given I have imported "monday" into a new dataset "pets"
    When I copy the folder of "pets" by hand next to the original
    And I restart Pixano
    Then my library holds exactly one dataset, named "pets"
