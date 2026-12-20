Importing a COCO dataset now reads each annotation's `score` into the bounding box confidence, instead of
always showing 1.00. Annotations without a `score` keep the confidence 1.0. Analysis reports a `score` that is
not a number from 0 to 1, with where it is, instead of the import failing partway. A COCO import interrupted
before this version cannot resume: start it again.
