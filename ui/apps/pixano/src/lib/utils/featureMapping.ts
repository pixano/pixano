/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import {
  Annotation,
  BaseSchema,
  BBox,
  Entity,
  Item,
  Keypoints,
  Mask,
  Message,
  MultiPath,
  TextSpan,
  Tracklet,
  type FeatureList,
  type FeaturesValues,
  type FieldInfo,
  type ItemFeature,
} from "$lib/types/dataset";
import type { FeatureValues } from "$lib/types/shapeTypes";
import type { CreateEntityInputs, EntityProperties, Feature } from "$lib/types/workspace";
import type {
  InputFeatures,
  ScalarFeatureType,
  TableInfo,
} from "$lib/utils/featureValidationSchemas";
import type { WorkspaceManifest } from "$lib/workspace/manifest";

function fieldInput(name: string, field: FieldInfo, sch: TableInfo): InputFeatures[number] | null {
  const common = {
    name,
    label: name,
    required: field.required ?? false,
    default: field.default,
    sch,
  };
  if (["int", "float", "str", "bool"].includes(field.type)) {
    const type = field.type as ScalarFeatureType;
    return field.collection
      ? { ...common, type: "collection", itemType: type }
      : { ...common, type };
  }
  return field.type === "list" ? { ...common, type: "list", options: [] } : null;
}

export function createFeature(
  obj: Item | Entity | Annotation,
  workspaceManifest: WorkspaceManifest,
  additional_info: string = "",
): Feature[] {
  const prefix = additional_info !== "" ? "[" + additional_info + "] " : "";
  return obj.getDynamicFields().flatMap((name) => {
    const field = workspaceManifest.tablesByName[obj.table_info.name]?.fields[name] ?? {
      type: "str",
      collection: false,
    };
    const input = fieldInput(name, field, {
      name: obj.table_info.name,
      group: obj.table_info.group,
      base_schema: obj.table_info.base_schema,
    });
    if (!input) return [];
    return [{ ...input, label: `${prefix}${name}`, value: obj.data[name], obj } as Feature];
  });
}

export const mapShapeInputsToFeatures = (
  shapeInputs: EntityProperties,
  formInputs: CreateEntityInputs,
) => {
  const features: Record<string, Record<string, ItemFeature>> = {};
  Object.entries(shapeInputs).forEach(([tname, feats]) => {
    features[tname] = Object.entries(feats).reduce(
      (acc, [key, value]) => {
        acc[key] = {
          name: key,
          dtype: formInputs.find((o) => o.name === key && o.sch.name === tname)?.type ?? "str",
          value,
        };
        return acc;
      },
      {} as Record<string, ItemFeature>,
    );
  });
  return features;
};

/**
 * The values that the app proposes for an attribute, if it has some. Only its own are read: an
 * attribute can be named `constructor`, which every object of JavaScript inherits.
 */
export const knownValues = (
  store: FeaturesValues | undefined,
  feature_class: keyof FeaturesValues,
  feature: string,
): FeatureList | undefined => {
  const lists = store?.[feature_class] ?? {};
  return Object.hasOwn(lists, feature) ? lists[feature] : undefined;
};

export const addNewInput = (
  store: FeaturesValues | undefined,
  feature_class: string,
  feature: string,
  value: string,
) => {
  if (store) {
    // add new inputs to lists of available values
    if (feature_class === "objects" || feature_class === "main") {
      const known = knownValues(store, feature_class, feature);
      if (!known) {
        const added = { restricted: false, values: [value] };
        store[feature_class] = { ...store[feature_class], [feature]: added };
      } else if (!known.values.includes(value)) {
        known.values.push(value);
      }
    }
  }
};
export const mapFeatureList = (featureList: FeatureList = { restricted: false, values: [] }) => {
  return [...(featureList.values ?? [])]
    .sort((a, b) => a.localeCompare(b))
    .map((value) => ({
      value,
      label: value,
    }));
};

export const getValidationSchemaAndFormInputs = (
  workspaceManifest: WorkspaceManifest,
  baseSchema: BaseSchema,
) => {
  //TODO: need to take schema relation into account (when schema relation available)
  //required when there is several differents tracks / entities / subentities for different purpose
  const featuresArray: InputFeatures = [];
  Object.entries(workspaceManifest.tablesByName).forEach(([tname, table]) => {
    const sch = { base_schema: table.baseSchema, fields: table.fields };
    let nonFeatsFields: string[] = [];
    let group = "entities";
    if ([BaseSchema.Entity, baseSchema].includes(sch.base_schema)) {
      if (baseSchema === sch.base_schema) {
        group = "annotations";
        if (baseSchema === BaseSchema.BBox)
          nonFeatsFields = nonFeatsFields.concat(BBox.nonFeaturesFields());
        if (baseSchema === BaseSchema.Keypoints)
          nonFeatsFields = nonFeatsFields.concat(Keypoints.nonFeaturesFields());
        if (baseSchema === BaseSchema.Mask)
          nonFeatsFields = nonFeatsFields.concat(Mask.nonFeaturesFields());
        if (baseSchema === BaseSchema.Tracklet)
          nonFeatsFields = nonFeatsFields.concat(Tracklet.nonFeaturesFields());
        if (baseSchema === BaseSchema.TextSpan)
          nonFeatsFields = nonFeatsFields.concat(TextSpan.nonFeaturesFields());
        if (baseSchema === BaseSchema.Message)
          nonFeatsFields = nonFeatsFields.concat(Message.nonFeaturesFields());
        if (baseSchema === BaseSchema.MultiPath)
          nonFeatsFields = nonFeatsFields.concat(MultiPath.nonFeaturesFields());
      } else {
        nonFeatsFields = nonFeatsFields.concat(Entity.nonFeaturesFields());
      }
      //TODO: custom fields from other types
      for (const feat in sch.fields) {
        if (!nonFeatsFields.includes(feat)) {
          const input = fieldInput(feat, sch.fields[feat], {
            name: tname,
            group,
            base_schema: sch.base_schema,
          });
          if (input) featuresArray.push(input);
        }
      }
    }
  });
  return { inputs: featuresArray };
};

export const getEntityProperties = (
  formInputs: CreateEntityInputs,
  initialValues: Record<string, Record<string, ItemFeature>>,
  objectProperties: EntityProperties,
) => {
  for (const feat of formInputs) {
    // A copy, put back whole: a state of Svelte ignores a new key that every object inherits, and an
    // attribute can be named `constructor`.
    const values = { ...objectProperties[feat.sch.name] };
    if (Object.hasOwn(values, feat.name)) continue;
    const initial = initialValues[feat.sch.name] ?? {};
    if (Object.hasOwn(initial, feat.name)) {
      const value = initial[feat.name].value;
      if (typeof value !== "object" || Array.isArray(value)) {
        values[feat.name] = Array.isArray(value) ? [...value] : value;
      }
    } else if (feat.default !== undefined) {
      values[feat.name] = (
        Array.isArray(feat.default)
          ? [...(feat.default as Array<string | number | boolean>)]
          : feat.default
      ) as FeatureValues;
    } else {
      if (feat.type === "collection") values[feat.name] = [];
      if (feat.type === "bool") values[feat.name] = false;
      if (feat.type === "str" || feat.type === "list") values[feat.name] = "";
      if (!feat.required && (feat.type === "int" || feat.type === "float")) {
        values[feat.name] = 0;
      }
    }
    objectProperties[feat.sch.name] = values;
  }
  return objectProperties;
};
