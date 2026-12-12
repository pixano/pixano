<!-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------->

<!-- The card inside the tooltip provider that the workspace page puts around it. -->
<script lang="ts">
  import { Tooltip } from "bits-ui";
  import type { ComponentProps } from "svelte";

  import ChildCard from "../ChildCard.svelte";

  let props: ComponentProps<typeof ChildCard> = $props();
</script>

<Tooltip.Provider>
  <ChildCard {...props} />
</Tooltip.Provider>
