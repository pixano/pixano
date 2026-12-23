# status: ready
# card: PM-227
# specs: [DATA-32, DATA-67, DATA-69, IO-4, IO-18, IO-37, IO-53, IO-59, IO-72, IO-74, IO-101, IO-102, API-6, API-10, API-12, API-18, API-24]
# allowed_paths: [src/pixano/api/**, src/pixano/cli/**, src/pixano/datasets/**, src/pixano/db/**]
# replaces: []
@US-5
Feature: Work in a dataset while it fills
  As a person who annotates, I want to open a new dataset and work on its first images while the others are still arriving,
  so that I do not wait for the end of a long import, and lose nothing when it stops halfway.

  An image has arrived when I can see it in the dataset through the Pixano API.

  Out of scope: resuming an import that stopped (US-6), adding to a dataset that exists,
  replacing a dataset, datasets filled by a recorder and the Library interface.

  Background:
    Given my Pixano library is empty
    And my folder "holidays" holds enough images for its import to last several seconds
    And I have chosen not to compute embeddings or statistics after an import

  @AC-1
  Scenario: My dataset is in the library before its first image arrives
    When I start to import "holidays" into a new dataset "trip"
    And I watch "trip" until the import job reaches its final status
    Then I saw "trip" in my library while it held no image and the job was running
    And I could open "trip" while it held no image and the job was running

  @AC-2
  Scenario: Images appear as they arrive
    When I start to import "holidays" into a new dataset "trip"
    And I watch "trip" until the import job reaches its final status
    Then I saw "trip" hold some of the images of "holidays", but not all, while the job was running
    And the final status of that job is "done"
    And "trip" holds each image of "holidays" exactly once, and no other image

  @AC-3
  Scenario: The box I draw during the import is kept
    When I start to import "holidays" into a new dataset "trip"
    And I draw a box on the first image that arrives, while the job is still running
    And I follow the import job to its final status
    Then the final status of that job is "done"
    And my box is on that image, as I drew it
    And "trip" holds each image of "holidays" exactly once, and no other image

  @AC-4
  Scenario: A damaged image stops the import, but not my work
    Given an image near the end of "holidays" is damaged
    When I start to import "holidays" into a new dataset "trip"
    And I draw a box on the first image that arrives, while the job is still running
    And I follow the import job to its final status
    Then the final status of that job is "error"
    And the error of that job names the damaged image
    And "trip" still holds every image that I saw arrive, and at least one
    And my box is on that image, as I drew it

  @AC-5
  Scenario: Cancelling the import keeps what has arrived
    When I start to import "holidays" into a new dataset "trip"
    And I draw a box on the first image that arrives, while the job is still running
    And I cancel the import job
    And I follow the import job to its final status
    Then the final status of that job is "cancelled"
    And "trip" still holds every image that I saw arrive, and at least one
    And my box is on that image, as I drew it

  @AC-6
  Scenario: What has arrived is still there after Pixano stops suddenly
    When I start to import "holidays" into a new dataset "trip"
    And I draw a box on the first image that arrives, while the job is still running
    And Pixano is killed before the import ends
    And I start Pixano again
    Then "trip" still holds every image that I saw arrive, and at least one
    And my box is on that image, as I drew it
