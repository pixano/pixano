Importing a COCO dataset now reads each annotation's `score` into the bounding box confidence, instead of always showing 1.00. Annotations without a `score` keep the confidence 1.0.
