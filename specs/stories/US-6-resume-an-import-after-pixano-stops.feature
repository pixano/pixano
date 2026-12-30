# status: ready
# card: PM-228
# specs: [DATA-69, DATA-71, IO-37, IO-53, IO-59, IO-61, IO-62, IO-72, IO-74, IO-101, IO-102, API-6, API-18, API-24, API-26]
# allowed_paths: [src/pixano/api/**, src/pixano/cli/**, src/pixano/datasets/**, src/pixano/db/**]
# replaces: []
@US-6
Feature: Resume an import after Pixano stops
  As a person who annotates, I want to resume an import that Pixano did not finish,
  so that the missing images arrive without a second copy of the others, and without undoing my work.

  Pixano makes one record for each image.
  An image has arrived when I can see it in the dataset through the Pixano API.

  Out of scope: resuming an addition to a dataset that exists, resuming after the folder of images changed,
  what becomes of an image when its record is deleted, replacing a dataset and the Library interface.

  Background:
    Given my Pixano library is empty
    And my folder "holidays" holds enough images for its import to last several seconds
    And I have chosen not to compute embeddings or statistics after an import
    And I have started to import "holidays" into a new dataset "trip"
    And some images of "holidays" have arrived in "trip", but not all

  @AC-1
  Scenario: The missing images arrive, and none arrives twice
    Given Pixano was killed before the import ended
    When I start Pixano again
    And I resume the import job
    And I follow the import job to its final status
    Then the final status of that job is "done"
    And "trip" holds each image of "holidays" exactly once, and no other image

  @AC-2
  Scenario: The box I drew before the stop is kept
    Given I have drawn a box on an image that has arrived
    And Pixano was killed before the import ended
    When I start Pixano again
    And I resume the import job
    And I follow the import job to its final status
    Then the final status of that job is "done"
    And my box is on that image, as I drew it
    And "trip" holds each image of "holidays" exactly once, and no other image

  @AC-3
  Scenario: A record that I deleted before the stop does not come back
    Given I have deleted the record of an image that has arrived
    And Pixano was killed before the import ended
    When I start Pixano again
    And I resume the import job
    And I follow the import job to its final status
    Then the final status of that job is "done"
    And "trip" does not hold the record that I deleted
    And "trip" holds exactly one record for each other image of "holidays", and no other record
