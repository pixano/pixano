# status: tests_locked
# card: PM-245
# specs: [DATA-54, DATA-67, DATA-80, IO-37, IO-53, IO-54, IO-72, IO-74, IO-101, IO-102, IO-103, IO-151, API-4, API-6, API-10, API-18, API-22, API-96, API-103]
# allowed_paths: [src/pixano/api/**, src/pixano/cli/**, src/pixano/datasets/**, src/pixano/db/**, src/pixano/schemas/**]
# replaces: []
@US-7
Feature: Create an empty dataset, then fill it with my images
  As a person who annotates images, I want to create a dataset first, by its name and what it holds, and to fill it next,
  so that I start from my project and not from a folder.

  To create a dataset, I give its name and say that it holds images. Pixano requires nothing else.
  I may also declare attributes of an object, such as its category.
  I never choose an annotation type: every dataset takes every kind of annotation.
  I then fill the dataset with existing images: I upload a folder, review the plan, then confirm the import.

  Out of scope: filling a dataset by ingestion, from a recorder; datasets of videos;
  adding an attribute to a dataset that exists; and the Library interface.

  Background:
    Given my Pixano library is empty
    And my folder "monday" holds 3 images
    And I have chosen not to compute embeddings or statistics after an import

  @AC-1
  Scenario: My new dataset is in my library before it holds any image
    When I create a new dataset "pets" of images
    Then my library holds exactly one dataset, named "pets"
    And "pets" holds no image

  @AC-2
  Scenario: I fill my empty dataset with existing images
    When I create a new dataset "pets" of images
    Then my library holds exactly one dataset, named "pets"
    When I add "monday" to the dataset "pets"
    And I follow the import job to its final status
    Then the final status of that job is "done"
    And my library holds exactly one dataset, named "pets"
    And "pets" has the same ID as before
    And "pets" holds each image of "monday" exactly once, and no other image

  @AC-3
  Scenario Outline: I annotate as I want, without having chosen an annotation type
    When I create a new dataset "pets" of images
    Then my library holds exactly one dataset, named "pets"
    When I add "monday" to the dataset "pets"
    And I follow the import job to its final status
    Then the final status of that job is "done"
    When I draw <drawing> on an image of "pets"
    Then what I drew is on that image, as I drew it

    Examples:
      | drawing    |
      | a box      |
      | a mask     |
      | a polygon  |
      | a polyline |
      | keypoints  |

  @AC-4
  Scenario: I fill in an attribute that I declared when I created the dataset
    When I create a new dataset "pets" of images, whose objects have a "category"
    Then my library holds exactly one dataset, named "pets"
    When I add "monday" to the dataset "pets"
    And I follow the import job to its final status
    Then the final status of that job is "done"
    When I draw a box on an image of "pets", around an object of the category "cat"
    Then what I drew is on that image, as I drew it
    And its object has the category "cat"

  @AC-5
  Scenario: A new dataset cannot take a name that is already taken
    When I create a new dataset "pets" of images
    Then my library holds exactly one dataset, named "pets"
    When I ask to create a new dataset "pets" of images
    Then my request is refused with the status 409 and the code "name_taken"
    And my library holds exactly one dataset, named "pets"
    And "pets" has the same ID as before
