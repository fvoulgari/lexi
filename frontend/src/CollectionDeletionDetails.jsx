import { useQuery } from "@tanstack/react-query";
import PropTypes from "prop-types";
import { request } from "./api.js";

export default function CollectionDeletionDetails({ collection, text }) {
  const preview = useQuery({
    queryKey: ["collection-deletion-preview", collection.id],
    queryFn: () => request(`/api/collections/${collection.id}/deletion-preview`),
    retry: false,
  });
  return (
    <>
      <p>{text.deleteEffect}</p>
      {preview.data && (
        <p role="status">
          {text.deleteCounts
            .replace("{removed}", preview.data.removed)
            .replace("{preserved}", preview.data.preserved)}
        </p>
      )}
      {collection.visibility === "published" && <p>{text.deletePublication}</p>}
    </>
  );
}

CollectionDeletionDetails.propTypes = {
  collection: PropTypes.object.isRequired,
  text: PropTypes.object.isRequired,
};
