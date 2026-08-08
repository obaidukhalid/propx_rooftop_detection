import geopandas as gpd
import rasterio
from rasterio.mask import mask

def crop_raster_by_tile_vector(input_raster_path, vector_mask_path, output_raster_path):
    # 1. Load the vector file covering box 110-074
    vector_df = gpd.read_file(vector_mask_path)
    
    # Extract total bounding box / convex hull geometry
    bounding_shape = [vector_df.geometry.unary_union.envelope]
    
    # 2. Open the large 46/3 raster file (DOM or RGB)
    with rasterio.open(input_raster_path) as src:
        # Crop raster to vector bounds
        out_image, out_transform = mask(src, bounding_shape, crop=True)
        out_meta = src.meta.copy()
        
        # Update metadata header for the new cropped image
        out_meta.update({
            "driver": "GTiff",
            "height": out_image.shape[1],
            "width": out_image.shape[2],
            "transform": out_transform
        })
        
        # 3. Save cropped raster file
        with rasterio.open(output_raster_path, "w", **out_meta) as dest:
            dest.write(out_image)
            
    print(f"Successfully cropped {input_raster_path} -> {output_raster_path}")

# --- EXECUTION ---
# Crop DOM raster
crop_raster_by_tile_vector(
    input_raster_path="DOM_46_3.tif",
    vector_mask_path="baukoerpermodell_110-074.gpkg",
    output_raster_path="DOM_110-074_cropped.tif"
)

# Crop RGB Orthofoto
crop_raster_by_tile_vector(
    input_raster_path="Orthofoto_46_3.jpg",
    vector_mask_path="baukoerpermodell_110-074.gpkg",
    output_raster_path="RGB_110-074_cropped.tif"
)