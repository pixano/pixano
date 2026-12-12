# Sentences for the stories

<!-- Written by `uv run python -m tests.acceptance.catalogue`. Do not edit it by hand. -->

The sentences that the step definitions of [`steps/`](./steps/) read today. A scenario may use any other sentence: it then needs a new step definition, which comes with the tests of its story (STORY-24).

A name in braces stands for a value: a number, a text between quotes, or `{names}`, several names between quotes as in `"a", "b" and "c"`. An `And` or a `But` continues the step above it, so it uses the sentences of the same list.

## Given: what the scenario starts from

### Datasets

- `a dataset with the images {names}`: Imports a dataset with one record per image. A record has the name of its image as its id.
- `a dataset with the image "{name}", which holds {count} box` or `a dataset with the image "{name}", which holds {count} boxes`: Imports a dataset with one image, and that many boxes on it, each on an entity of its own.

## When: what the user does

### Boxes

- `I add a box to the record "{record}"`: Adds a box with valid coordinates to the record that has this id, whether it exists or not.
- `I add a box to the record "{record}", with the coordinates "{coordinates}"`: Adds a box with the coordinates as they are written, separated by commas: "left, top, width, height".
- `I ask for the box "{box}"`: Asks the REST API for the box that has this id.

### Records

- `I ask for its records`: Asks the REST API for the records of the dataset, with no page size and no sort.
- `I ask for {size} of its records`: Asks the REST API for the first records of the dataset, that many at most.
- `I ask for {size} of its records, after the first {offset}`: Asks the REST API for that many records at most, once it has left out the first ones.

## Then: what the user observes

### Boxes

- `the dataset holds {count} box` or `the dataset holds {count} boxes`: Asks the REST API for the boxes of the dataset, and checks how many it counts.

### Answers of the REST API

- `the answer has the status {status}`: Checks the HTTP status code of the last answer.
- `the message names "{name}"`: Checks that the error message of the last answer holds this name.

### Records

- `the records come in the order {names}`: Checks that the last answer holds these records and no other, in this order.
- `the answer counts {count} records in all`: Checks the total that the last answer gives, whatever the size of its page.
